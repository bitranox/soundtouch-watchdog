# soundtouch-watchdog M2 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development (recommended) or bitranox:process-plan-executor to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the read-only `check` into an alerting service: state with a per-speaker
last-known-good, an alert policy, email and ntfy delivery, `serve`, `accept`, `test-alert`,
`self-check` and `install-service`, plus the three code changes checkpoint C1 decided for M1.

**Architecture:** The M1 layering stays: a pure domain (what a reading observes, the
last-known-good diff, the alert policy, the digest text), an application layer (the pass use case
and the serve loop over ports), adapters (state file, notifiers, heartbeat, signals, systemd) and
the composition root. A pass holds the state lock from its first read to its last state write, so
`accept` and a running `serve` cannot interleave. Every new behaviour is tested end to end through
the M1 `FakeSite` with a fake clock and spy notifiers.

**Tech Stack:** as M1 (Python 3.10-3.14, uv, bmk, rich-click, lib_layered_config, lib_log_rich,
pydantic 2, httpx2, lxml, orjson, btx_lib_mail, pytest, pyright strict, ruff, import-linter),
plus `tzdata` for named time zones and `platformdirs` for the per-user state directory. A task takes the best, most modern library for its job
(owner, 2026-09-28); a dependency is never avoided for its own sake.

## Global Constraints

Everything under "Global Constraints" in `docs/plans/2026-09-27-soundtouch-watchdog-implementation.md`
still binds, verbatim. M2 adds:

- Still read-only towards speakers and the service: no task in M2 writes to either. The only
  outbound writes are notifications and the heartbeat GET.
- A watchdog that cannot alert must not run quietly: `serve` refuses to start (exit 78) with no
  notifier configured, and exits non-zero when its start message cannot be delivered.
- Every state change goes through `StateStore`; nothing else writes the state file, and only
  `serve` creates it.
- Secrets (SMTP password, ntfy token, heartbeat URL) are `SecretStr` at the boundary and never
  reach a log line, an alert body or argv.
- The CLI keeps exit codes 0 fine / 1 findings / 2 could not tell / 78 configuration; `--json`
  prints one envelope on every path (C1 decision 6).

---

## Inputs, frozen

- `main` at `414e728`; this plan's branch `watchdog-m2` starts there.
- The M1 plan's HIGH and MID sections (the M2 components are listed there).
- The C1 decisions, recorded in `EXECUTION-USER-REVIEW.md` (git-ignored) on 2026-09-28:
  1. version 1 is released after M2; repair ships later as a minor;
  2. heartbeat: a "was not running from X to Y" message on start (default on) plus an opt-in
     dead-man GET to a configured URL;
  3. `install-service` is a command (Linux/systemd), verifies as the target user, has `--print`;
  4. the ten design corrections of the M1 plan are confirmed;
  5. a service that answers with zero speakers gives verdict UNKNOWN (exit 2);
  6. `--json` prints an `ok:false` envelope on every failure path; a crash exits 2, not 1;
  7. `config-deploy --dir-mode/--file-mode` refuse setuid/setgid/sticky, world-write, a
     directory without owner rwx and a file without owner rw;
  8. (after the outline review) "answers but the radio source is not READY" counts on the
     `unreachable` streak, with the detail saying which; `fell-off` keeps only hard facts.
- The home site's C1 run (all fine, matching its guard) and the owner's guard sources, read for
  the alert policy: `soundtouch_alarm.py` (streak, hold, cooldown, recovery),
  `soundtouch_presets_guard.py` (thresholds and their measurement), the replay tools. Their
  RULES are ported; no private code is copied into this public repo.
- The parked review rows marked M2 in `.bitranox/sdd/final-review-triage.md` (git-ignored):
  rows 7, 8, 17, 19, the final review's `read_capped` deadline, and the device-entry keying.
- An adversarial review of the first outline (commit `94fcd2c`): one blocker and seven important
  findings, all taken in below; the one that reversed a confirmed correction went to the owner
  (C1 decision 8).

## Decisions this plan takes (autonomous, logged in EXECUTION-USER-REVIEW.md)

1. **A speaker the watchdog knows stays expected.** The expected set of a pass is the service's
   device list plus every speaker with a last-known-good. One the service no longer lists is
   still read at its last known IP and raises `fell-off` ("no longer in the service's device
   list") while the service is up. Without this, a speaker dropped by an AfterTouch upgrade would
   simply stop being watched, the one case the product exists for. `accept` is how a speaker is
   retired: it drops the last-known-good of every speaker the service no longer lists.
2. **One fault, one streak.** "Did not answer" and "answers, radio not READY" both feed
   `unreachable` (C1 decision 8). `fell-off` is only: account URL on a Bose host, account binding
   lost or changed against last-known-good, missing from the device list.
3. **A reading holds a streak it cannot speak for.** Which keys a reading observes is computed by
   one pure function, `observe`, never inferred from a missing finding. A speaker that did not
   answer holds every speaker kind but `unreachable`; one whose radio source is not READY, or
   that is wedged, also holds `fell-off` (its account binding is not judged then, and the key
   has that cause among its three); one that reports no account holds the
   stored-copy kinds (`unregistered` masks them); a speaker read without its stored rows holds
   `short`, `account-short` and `disagrees`; a site pass holds `station-dead`. A station pass
   observes every station key it probed; a stream no preset holds any more is cleared, with a
   recovery if it had alerted, unless a speaker whose presets the pass could not see last held it
   (`WatchState.last_seen`: the presets on its latest TRUSTED reading, whatever that pass
   found, since a fault freezes the last-known-good; a speaker never seen holds every unprobed
   stream). A confirm hold is only confirmed by a positive reading; a held reading keeps it
   pending. A pass with no non-cloud speaker margeURL heard, and a BMX registry that does not
   name `service_url` alone, holds `registry-foreign` too: `service_url` may legitimately differ
   from what the speakers use (loopback, a compose name), so such a pass cannot tell a foreign
   registry from a merely differently-named one and must not alert or falsely recover on it
   (`classify.registry_judged`, shared by `classify` and `observe`; fixes review-merge-006bc0d.md
   I1, a false urgent alert every night the speakers sleep).
4. **Clock is read on every site pass**, not on its own 15-minute clock: `/clockTime` is one of
   the five requests M1 already makes per speaker. Intervals: site pass 10 min, station pass daily.
5. **The state lock covers the whole pass.** `serve` takes it before the first read and releases
   it after the policy fold and the promote are written; `accept` waits for it (and says so). It
   is taken again briefly to record a delivery. The lock is `filelock.FileLock` on a separate
   `state.json.lock` (never the state file: `os.replace` swaps its inode) with
   `fallback_to_soft=False`: `fcntl.flock` on POSIX and `LockFileEx` on Windows, both released by
   the OS when the holder dies, so there is no stale lock to break; a filesystem without flock
   fails closed instead of silently degrading to a stale-prone soft lock. Task 5's deadlines bound how long a pass can hold it.
6. **Only `serve` creates the state file.** `accept` and `self-check` print the path they use and
   refuse when it does not exist, so an `accept` run as the wrong user cannot succeed against a
   file `serve` never reads. They also refuse (exit 78, naming the file and its owner), before
   they take the lock, a state file another user owns (POSIX; Windows stat reports no owning user),
   so `sudo accept` can neither re-own the state file nor leave a root-owned lock file.
7. **A corrupt state file is moved aside** (`state.json.corrupt-<epoch>`), replaced by a fresh
   state, and reported once in the next message; last-known-good starts over.
8. **The watchdog reports itself.** Three consecutive passes that raise send one message naming
   the error; the next completed pass sends the recovery. A pass that runs past its wall-clock
   deadline (a DNS lookup is outside every httpx timeout) ends the process with exit 70, so
   systemd or compose restarts it and the start message reports the gap. The dead-man GET is sent
   only after a pass whose due messages were all delivered, so a watchdog that cannot alert also
   stops pinging.
9. **Delivered means at least one notifier took it,** and a notifier that keeps failing is itself
   a finding: its own key (`notifier-failing`, subject `notifier:<name>`, threshold 3) is sent
   through the notifiers that work. A recovery message that could not be delivered stays due.
10. **"Never alerted" is explicit** (`last_alert_at: int | None`), never inferred from 0: a fake
    clock starting at 0 would otherwise lose the first alert, the bug the owner's alarm module
    documents.
11. **Last-known-good differences that are findings:** a button last-known-good had that is now
    empty on the speaker AND absent from the service's copy gives `short`; an account binding lost
    or changed gives `fell-off`. A change both sides agree on (a station swapped in the player)
    is promoted silently. A speaker is promoted only when reachable, radio READY, not wedged and
    free of alerting findings; the first pass's message lists every speaker with the preset count
    it took as last-known-good, so an install that starts broken (both sides empty) is visible.
12. **Thresholds are labelled.** Measured by the owner's guard journal: `unreachable` 18 (the
    guard's value). Task 9's replay re-checked it through this policy: the one long outage in
    that journal was the service, not the speakers (the guard logged every speaker as an error
    when its service call failed), and this policy reports it as `service-down`. What still
    bounds 18 from below is the sleeping WiFi speaker: over ten wake phases one minute apart it
    alerts in some phase at 16 and in none at 17 or 18, so 18 clears it by one pass. The owner
    kept 18 (2026-09-28). No journal read so far shows a real speaker outage at a pass-sized
    cadence: the other site's guard ran hourly there, so most wakes of a ten-minute poller find
    no newer run and a streak counts hours.
    Provisional, pending C2: short 1, account-short 1, disagrees 2, wedged 2, fell-off 2,
    clock-reset 2, station-dead 2 (daily passes), service-down 3, device-entry-unreadable 1,
    unregistered 1 (like account-short, a stored fact that does not flap), notifier-failing 3,
    registry-foreign 2 (a stored setting like unregistered, so this principle would give it 1;
    kept at 2 since it also guarded, before decision 3's registry-judged rule, against one pass
    hearing fewer speakers than usual - a narrower guard than it looked, now that such a pass
    holds the key instead). `absolute-location` is silent (never alerts, `_NEVER_ALERTS_THRESHOLD`
    in `Thresholds.by_kind`): the preset it names still plays.
    The policy refuses to start without a threshold for every kind. Cooldown 6 h, spanning
    episodes as in the owner's alarm (a fault that clears and returns alerts once per cooldown;
    a suppressed episode owes no recovery). Confirm hold 5 min: `Folded.pending` names the held
    keys so the loop runs a pass that can see them (a station pass for `station-dead`), and a
    recheck is folded with `confirm`, which moves only the held keys, since thresholds count
    regular passes. Task 9's acceptance: the replayed journal alerts on the 2026-08-21 outage
    within 3 h and on no sleeping WiFi speaker. Met: `service-down` alerts 26 to 35 min into
    that outage, by wake phase (threshold 3 in 10-min passes plus the 5-min hold), and the
    sleeping speaker alerts in none of the ten wake phases tried at `unreachable` 18. That
    journal is at the pass cadence: at most one wake per phase, of about 2,690, found no newer
    run (the other site's journal has 590 gaps longer than 1.5 passes).
13. **Account ids are shortened in messages** to their last four characters: an ntfy topic can be
    public, and the owner needs to tell accounts apart, not read them.
14. **One structured log line per pass** (counts per kind, dues, delivered, duration), as the
    design's "nothing silent" asks.
15. **A speaker is who its own `/info` says.** `SpeakerReading.resolved()` runs inside both
    `classify_speaker` and `observe`: a speaker the device list named by its address takes its own
    id, and a box answering with another id than it was read as means the speaker read did NOT
    answer (the address moved to another box), with nothing the other box said kept. Task 8
    promotes from resolved readings only, so no last-known-good is ever keyed by an address;
    Task 14's fallback reads at a last-known IP rely on the same rule.

## Task outline (the detailed tasks follow)

| #   | Task                                 | Delivers                                                                                                                                                                            |
|-----|--------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| 1   | C1-5: zero speakers is UNKNOWN       | `CheckResult.reason`; verdict UNKNOWN when the service lists nothing; table and JSON say why                                                                                        |
| 2   | C1-6: failure envelope               | root defers a config load error; `check --json` prints `{ok:false, error:{kind,message}}`; crash exits 2                                                                            |
| 3   | C1-7: safe deploy modes              | `check_deploy_mode(mode, is_directory)`; two option callbacks; refusal names the bit                                                                                                |
| 4   | Classify hardening                   | radio-not-READY reported as `unreachable`; device-entry subject keyed per entry; review rows 5-9 fixed and pinned                                                                   |
| 5   | Pass deadlines                       | an overall deadline per speaker and per service call in `read_capped`; prober `budget_s` from settings                                                                              |
| 6   | Domain state and observation         | `AlertKey`, `KeyState`, `Baseline`, `WatchState`; `observe(site, expected, last_seen, stations_probed) -> Observed`                                                                 |
| 7   | Alert policy                         | `fold(...)`, `mark_delivered(...)`; streak, hold, confirm, cooldown, recovery; the alarm module's cases ported as tests                                                             |
| 8   | Last-known-good                      | `baseline_findings(...)`, `promote(...)`, missing-from-list; findings merged per key                                                                                                |
| 9   | Replay and thresholds                | `scripts/replay_guard_journal.py` (tested mapping, own resample/sweep) over a synthetic journal; real journals locally                                                              |
| 10  | Digest                               | `compose_digest(...) -> Message`: grouped by account, fixes, streak, version change, accept hint, first-pass summary                                                                |
| 11  | Settings                             | `[watchdog.intervals/thresholds/alerts/heartbeat/state]` with the Task 2 loader shared by every command; the owner's zone by name needs `tzdata` on Windows                         |
| 12  | State store                          | JSON schema v1 (keys with `accept_may_fix`, the latest `VersionChange`), atomic write, OS lock over the whole pass, corrupt file moved aside and reported                           |
| 13  | Notifiers                            | `Notifier` port; `EmailNotifier`, `NtfyNotifier`; `deliver(...)` with per-notifier health                                                                                           |
| 14  | One watched pass                     | expected set, `read_site(fallback_devices=...)`, `run_pass(...)`: read, classify, diff, `merge_findings`, fold, promote, one log line; the digest's `accounts` keyed by resolved id |
| 15a | `serve`: the loop                    | scheduler over `Clock` and `Sleeper`; recheck passes for confirm holds; SIGTERM-clean; pass wall-clock deadline                                                                     |
| 15b | `serve`: telling the owner it lives  | start and gap message, first-pass summary, failing passes, dead-man GET (`HttpHeartbeat`) after delivered passes                                                                    |
| 16  | `accept`, `test-alert`, `self-check` | deliberate change becomes last-known-good (retires unlisted speakers and their keys); per-notifier test; config + state check                                                       |
| 17  | `install-service` and compose        | unit with explicit User/Group/StateDirectory, verified as the user via `self-check`; `--print`; compose example                                                                     |

Library choices for Tasks 12-17 (audit, 2026-09-28; the best library wins, a dependency is no cost):

- Task 12: lock with `filelock` (decision 5); write atomically with stdlib (temp file in the same
  directory, fsync, `os.replace`, fsync the directory; `atomicwrites` is archived); the schema is a
  pydantic model with `schema_version: Literal[1]`, a validation or JSON error means corrupt.
- Task 13: ntfy over httpx2 through `DeadlineTransport` and `read_capped` (the ntfy client
  libraries use `requests`, which bypasses the deadlines), JSON publish so a non-ASCII title is
  not a header; the token a `SecretStr` sent as Bearer. No in-pass retry: the next pass and the
  `notifier-failing` streak are the retry.
- Task 15a: stdlib, not APScheduler (its own threads on the real clock defeat the Clock and
  Sleeper ports): `threading.Event.wait` as the sleeper, SIGTERM sets the event, the pass
  deadline a `threading.Timer` that dumps tracebacks (`faulthandler`) then `os._exit(70)`.
- Task 15b: the heartbeat GET compares the status itself and never calls `raise_for_status()`:
  httpx2's error message carries the full URL, and with it the secret token (probed).
- Task 15a: the settings refuse a pass deadline one slow pass can outlast (four service calls,
  one speaker read, one stream probe), but a large site's pass grows with its speakers and
  streams: apply the deadline per phase, or scale it with the expected set.
- Task 17: nothing in the environment moves the state file (serve and accept see different
  environments), so `install-service` writes `watchdog.state.directory` into the config next to
  the unit's `StateDirectory=`. The unit is generated from a template, escaped per systemd.syntax (`%%`, `$$`), not
  configparser or `shlex.quote`; a Linux-only test runs `systemd-analyze verify` on it.

Checkpoint C2 follows Task 17: a read-only week at the home site beside its guard.
