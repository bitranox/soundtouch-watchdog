# config.d Regrouping and the Tunables (rank 32) Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development (recommended) or bitranox:process-plan-executor to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every setting, magic number and constant an owner might want to change lives in a shipped
`config.d` file, one file per sensible group, while every existing section name, key name, value,
environment variable and installed drop-in keeps working.

**Architecture:** The shipped `defaultconfig.d/60-watchdog.toml` (all `[watchdog.*]` tables but the
message switches) is split into grouped companion files `60`-`67`; section names do not move, so
lib_layered_config's per-key merge gives the same merged document. Then each hard-coded tunable
becomes a bounded field of the existing settings model of its group, read from settings at its one
use, and the code default arguments that repeat a configured value are removed so a caller must pass
the setting.

**Tech Stack:** Python 3.10+, pydantic v2 settings models (`adapters/config/watchdog.py`),
lib_layered_config (`.d` files merged in name order, per key), rtoml in tests, pytest, pyright
strict, ruff, import-linter, bmk (`make test`).

**Inputs (frozen):** design section "B2. config.d regrouping and the tunables (rank 32)" of
`~/.claude/plans/frolicking-knitting-catmull.md` (written 2026-10-12, before rank 29's clock repair
and rank 33's message switches landed); OPEN-WORK.md rank 32 line; this plan's inventory below was
taken on main at `ce93683`.

## Global Constraints

- **Owner request, verbatim (2026-10-12 10:19):** "make sure that all magic numbers, settings,
  constats a user might want to change are in seperate config files in the config.d directory, with
  sensible grouping".
- **B2 rule 1:** section names stay the same, so every environment variable, user config and
  installed drop-in keeps working. Only the SHIPPED files are regrouped. Existing key names do not
  change either.
- **B2 rule 2:** each newly exposed constant becomes a model field with bounds; the code reads it
  from settings, and every derived figure follows it (stop latency, the generated unit's
  `TimeoutStopSec` and `RestartSec` lines, the compose `stop_grace_period` comment, the doctests).
- **B2 rule 3:** protocol facts and safety bounds stay constants (for example port 8090, exit codes,
  file modes, body caps that only protect memory).
- **B2 rule 4 (drift):** drop the default arguments that repeat a configured value, so a caller
  must pass the setting.
- **B2 rule 5:** `config-deploy` writes every `.d` file with every value commented out; a value must
  stay on one line (`commented_example` refuses a multi-line value).
- **Invariant:** `soundtouch-watchdog config --format json`, run with no deployed layer, gives the
  same document before and after each task, minus exactly the keys that task adds (procedure:
  "The config invariant check" below). Task 1 adds none.
- **Python floor 3.10:** no `tomllib` (tests use `rtoml`), no `enum.StrEnum`, no
  `typing.override`, no PEP 695 syntax.
- **pyright strict, 0 errors, no suppressions:** no `# type: ignore`, no `# pyright: ignore`, no
  config carve-out; define the type instead.
- **ruff rules are solved, never exempted:** no new `# noqa`, no per-file-ignore. Constant and
  member names keep `pass`, `token`, `pwd`, `password` and `secret` out of their words (ruff S105).
- **No private data:** no real host names, speaker names, room names, addresses or account ids in
  code, tests, docs or commit messages. Examples use `192.0.2.x`, `example.com`, `aftertouch.lan`.
- **Docs describe the current code:** no "moved from" narrative in docstrings, comments or TOML
  comments (a CHANGELOG entry may say what changed for an upgrader).
- **Commits:** one commit per task, message given in the task, ending with
  `(rank 32, task N)`. No `Co-Authored-By` line and no mention of Claude or AI (owner's rule).
- **Gate per task (in the worktree):** `.venv/bin/ruff check .`, `.venv/bin/ruff format --check .`,
  `.venv/bin/pyright` (0 errors; the loaded configuration file and the analysed file count must be
  the worktree's own), `.venv/bin/lint-imports`, `.venv/bin/pytest -m "not integration" -q`,
  `.venv/bin/pytest --doctest-modules src -q`. `make test` after the last task.

## Prerequisites

- Rank 41 (the two gate blockers: the lib_log_rich 8 floor with the compose `exclude-newer`
  instant, and the `mkfifo` skipif) is merged into main first: until it lands every `make test` is
  red, so no task here could prove its gate.
- Work in a worktree off main (`bitranox:git-worktrees`), branch `rank32-config-regroup`,
  `WT=<the worktree path>`. Build its venv once with `make test` before the first task. Never run
  anything that writes in the main checkout: it holds uncommitted files of another session.
- The owner's answers to "Open questions for the owner" below. Task 8 depends on Q1 and Q2,
  Task 5 on Q3, Task 9 exists only if Q4 is answered "expose", and Task 1's CHANGELOG/INSTALL text
  on Q5. This plan is written for the recommended answers; each task says what changes otherwise.

## Inventory of the current tree (main `ce93683`)

### Shipped files in `src/soundtouch_watchdog/adapters/config/defaultconfig.d/`

```
40-layered-config.toml     [lib_layered_config], [lib_layered_config.default_permissions]
50-mail.toml               [email], [email.attachments]
60-watchdog.toml           [watchdog] service_url, clock_tolerance_s
                           [watchdog.timeouts] speaker_s, service_s, stream_s, speaker_budget_s,
                             service_call_budget_s, stream_budget_s, email_budget_s,
                             stream_max_bytes, max_parallel
                           [watchdog.admin] username, password
                           [watchdog.intervals] site_pass_s, station_pass_s, pass_deadline_s
                           [watchdog.thresholds] one key per alerting finding kind (13)
                           [watchdog.alerts] cooldown_s, confirm_hold_s, site, timezone
                           [watchdog.heartbeat] secret_url, timeout_s
                           [watchdog.ntfy] server, topic, token, timeout_s
                           [watchdog.state] directory
                           [watchdog.repair] enabled, dry_run, kinds, window_s,
                             speaker_service_url, settle_s, verify_after_s, quiet_s,
                             repair_budget_s
                           [watchdog.repair.clock] ntp_servers, ssh_timeout_s, ssh_user, ssh_binary
64-watchdog-messages.toml  [watchdog.messages.email], [watchdog.messages.ntfy]: start,
                             corrupt_state, alerts, recoveries, first_pass_summary,
                             failing_passes, passes_complete_again, repairs, muted_kinds
90-logging.toml            [lib_log_rich], [lib_log_rich.payload_limits]
```

### B2's 13 hard-coded tunables, as they stand

```
B2 name                     where now (file:line)                                  still there
FAILING_PASSES_REPORTED_AT  application/serve.py:187 (=3), used :931                yes
STALE_AFTER_SITE_INTERVALS  application/self_check.py:81 (=2), used :408, :425      yes
_RESOLVE_BUDGET_S           adapters/config/watchdog.py:115 (=12.0), :654, :1347    yes
RESTART_SEC_S               application/systemd_unit.py:76 (=60), used :264         yes
STOP_MARGIN_S               application/systemd_unit.py:72 (=60), used :203, :267   yes
LOCK_WAIT_MARGIN_S          application/pass_guard.py:90 (=30), used :140           yes
ntfy priorities             adapters/notifiers/ntfy.py:53-54 (_URGENT_PRIORITY=4,
                            _DEFAULT_PRIORITY=3), used :132                         yes
ntfy tags                   adapters/notifiers/ntfy.py:56-57 (("warning",),
                            ("information_source",)), used :133                     yes
COMMAND_TIMEOUT_S           adapters/process.py:21 (=120.0), default of
                            run_command :35; host.py:104 derives
                            CHECK_RUNTIME_MAX_S from it                             yes, MOVED by
                                                                                    rank 29 from
                                                                                    systemd/host.py
_SHORTEST_ACCOUNT_ENDING    domain/digest.py:37 (=4), used :245                     yes
MAX_REDIRECTS               adapters/stream/prober.py:27 (=5), used :67             yes
MAX_SERVICE_BODY_BYTES      adapters/aftertouch/client.py:30 (=4_194_304), :162     yes
```

(13 = the ten names plus the urgent and default priority and the two tag lists counted as the
three settings B2 named: priorities, tags.)

### B2's 6 drift literals, as they stand

```
CLOCK_TOLERANCE_S default   domain/classify.py:41 (=3600) as default of classify_site :63 and
                            classify_speaker :117; domain/accept.py:111 accept_site
reader budget               adapters/speaker/reader.py:46 budget_s: float = 30.0
client budget               adapters/aftertouch/client.py:51 call_budget_s: float = 30.0
prober max bytes            adapters/stream/prober.py:44 max_bytes: int = 4096
prober budget               adapters/stream/prober.py:45 budget_s: float = 15.0
EmailConfig vs 50-mail      no full test; tests/test_mail.py:1754-1773 pins starttls_verify,
                            local_hostname and the count limits only, and
                            tests/test_email_shipped_defaults.py pins the attachment lists
```

Every production caller already passes these (`adapters/site_access.py:63-75`,
`application/check.py:51`, `application/watch_pass.py:278,306`, `domain/accept.py:171`); only tests
lean on the defaults. `adapters/memory/clock.py:46` (`call_budget_s: float = 30.0`) is a test fake's
field, not a production default, and stays.

### New hard-coded values from the clock repair (rank 29), judged

```
FALLBACK_SOURCE "pool.ntp.org"    adapters/speaker/ssh_clock.py:38   a user might change it
                                                                     (offline site, own pool):
                                                                     Open question Q4
GATEWAY_TIMEOUT_S 5.0             ssh_clock.py:40                    safety bound of a local
                                                                     `ip route`: stays
_SSH_OPTIONS ConnectTimeout=8,    ssh_clock.py:58-66                 safety bounds inside the
ServerAliveInterval=5, Count=2,                                      configured ssh_timeout_s,
HostKeyAlgorithms, BatchMode,                                        and protocol facts of the
StrictHostKeyChecking                                                speaker firmware: stay
CANNOT_EXECUTE 126, exit codes    ssh_clock.py:43, domain/           protocol facts: stay
in domain/clock_repair.py:47-56   clock_repair.py
_DETAIL_LIMIT 200, _SHORTEST_CUT  ssh_clock.py:47,                   message-size safety
8                                 application/clock_repair.py:84     bounds: stay
repair window                     reads [watchdog.repair] window_s   already configured
```

Other module constants checked and left as constants (safety bounds or protocol facts):
`SPEAKER_PORT` 8090, `MAX_BODY_BYTES` (speaker parse), `FIELD_LIMIT`, every `_MAX_*_BYTES` of ntfy
and the heartbeat, `LOCK_WAIT_SLICE_S`, `DUMP_BOUND_S`, `WAIT_POLL_S`, `_PATIENCE_S`,
`CLOUD_MARKERS`, `JUDGED_SERVICES`, `_PASS_DEADLINE_MAX_S`, `_VERIFY_AFTER_MAX_S`, file modes.

### Tests that pin shipped TOML, and how config-deploy writes the `.d` files

- `tests/test_watchdog_settings.py:119-140`: `60-watchdog.toml` merged with
  `64-watchdog-messages.toml` (two NAMED files) equals `WatchdogSettings().model_dump()`; the clock
  table and the `repairs` switch pinned separately (`DEFAULTS_FILE`, `MESSAGES_FILE`).
- `tests/test_watchdog_settings.py:153-157`: `Thresholds` holds exactly one key per alerting
  finding kind (matters for Q3).
- `tests/test_deployed_companions.py`: the companion list is pinned (`:58-66`); every shipped
  companion, found by glob, comments out to no active value; a real deploy writes them all and
  `config.toml` decides.
- `tests/test_systemd_host.py:713-731`: copies the ACTIVE `60-watchdog.toml` (it sets
  `[watchdog.state] directory = ""`) beside the drop-in and proves the drop-in wins.
- `tests/test_systemd_unit.py:212-216`: the drop-in name sorts after every shipped file (glob).
- `tests/test_mail.py:1748-1773`, `tests/test_email_shipped_defaults.py`: parts of `50-mail.toml`.
- `config-deploy` (`adapters/config/deploy.py`): copies every packaged `defaultconfig.d/*.toml`
  through `commented_example` into a scratch source and lets lib_layered_config deploy it; it never
  deletes a file it no longer ships.

### B2 items already done or obsolete

- `64-watchdog-messages.toml` and its section: BUILT by rank 33 (B2 called it B1), as
  `[watchdog.messages.email]` / `[watchdog.messages.ntfy]`, per notifier.
- `[watchdog.alerts] muted_kinds`: OBSOLETE; rank 33 put `muted_kinds` in each
  `[watchdog.messages.<notifier>]` table.
- The `start_message` move: DONE by rank 33 (`[watchdog.heartbeat] start_message` is refused, 78).
- "Make the model-vs-TOML test read the merged defaults of all 6x files": HALF done (it merges two
  named files); Task 1 makes it a glob.
- "Test `50-mail.toml` against `EmailConfig()`": PARTLY done (four keys and the attachment lists);
  Task 2 makes it whole.
- `68-watchdog-reachability.toml`: out of scope (rank 31 owns it); the number stays free.
- B2's rank numbers are stale: OPEN-WORK has mail switches = 33, this = 32, the guard alarm = 34,
  the sampler = 31.

## The grouping (B2 adapted to the current sections)

```
40-layered-config.toml            [lib_layered_config.*]                              unchanged
50-mail.toml                      [email], [email.attachments]                         unchanged
60-watchdog-site.toml             [watchdog] service_url, clock_tolerance_s;
                                  [watchdog.admin]; [watchdog.state]
61-watchdog-intervals.toml        [watchdog.intervals] + stale_after_site_intervals,
                                  lock_wait_margin_s
62-watchdog-timeouts.toml         [watchdog.timeouts] + stream_max_redirects,
                                  service_max_bytes
63-watchdog-alerting.toml         [watchdog.thresholds]; [watchdog.alerts]
                                  + failing_passes_reported_at (Q3), account_ending_chars
64-watchdog-messages.toml         [watchdog.messages.email], [watchdog.messages.ntfy]  unchanged
65-watchdog-notifiers.toml        [watchdog.ntfy] + urgent_priority, default_priority,
                                  urgent_tags, default_tags; [watchdog.heartbeat]
66-watchdog-repair.toml           [watchdog.repair] + resolve_budget_s;
                                  [watchdog.repair.clock] (+ fallback_server if Q4)
67-watchdog-service-manager.toml  [watchdog.service_manager] restart_sec_s,
                                  stop_margin_s (Q1, Q2)
90-logging.toml                   [lib_log_rich.*]                                     unchanged
```

Deviations from B2, and why:
- `[watchdog.repair.clock]` did not exist when B2 was written; it joins `66` with its parent.
- `muted_kinds` is not in `63` (rank 33 placed it per notifier in `64`).
- `failing_passes` is not added to `[watchdog.thresholds]`: that table is pinned to one key per
  finding kind (`tests/test_watchdog_settings.py:153-157`), and `failing_passes` would read the same
  as the boolean `[watchdog.messages.*] failing_passes` beside it. Q3.
- The new section is `[watchdog.service_manager]`, not `[watchdog.service]`: in this codebase
  "service" means the AfterTouch service everywhere (`service_url`, `timeouts.service_s`,
  `service_down`). Q2.
- `command_timeout_s` stays a constant. Q1.

## The config invariant check (used by every task)

A scratch script, never committed. Create it once in the executor's scratch directory `$SCRATCH`:

```python
# $SCRATCH/config_diff.py
"""Compare two `config --format json` documents; AFTER may add only the named dotted keys."""

import json
import sys
from pathlib import Path


def _drop(document: dict, dotted: str) -> None:
    *parents, leaf = dotted.split(".")
    node = document
    for part in parents:
        node = node[part]
    del node[leaf]  # a KeyError means the named new key is missing from AFTER


before = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
after = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
for dotted in sys.argv[3:]:
    _drop(after, dotted)
if before != after:
    print("DIFFERENT")
    sys.exit(1)
print(f"SAME (after minus {len(sys.argv) - 3} new keys)")
```

Snapshot command (no deployed layer, no `.env`, the worktree's own install):

```bash
snapshot() {  # usage: snapshot <out.json>
  mkdir -p "$SCRATCH/iso/etc" "$SCRATCH/iso/home" "$SCRATCH/iso/cwd"
  (cd "$SCRATCH/iso/cwd" && env -i PATH=/usr/bin:/bin HOME="$SCRATCH/iso/home" \
     LIB_LAYERED_CONFIG_ETC="$SCRATCH/iso/etc" XDG_CONFIG_HOME="$SCRATCH/iso/home/.config" \
     "$WT/.venv/bin/soundtouch-watchdog" config --format json > "$1")
}
```

Before Task 1, once: confirm `"$WT/.venv/bin/python" -c 'import soundtouch_watchdog; print(soundtouch_watchdog.__file__)'`
prints a path under `$WT`, then `snapshot "$SCRATCH/config-base.json"`. Prove the instrument with a
known negative: copy the base, change `watchdog.intervals.site_pass_s` in the copy to 601, and
require `python3 "$SCRATCH/config_diff.py" "$SCRATCH/config-base.json" <copy>` to print
`DIFFERENT` and exit 1. Each task's last verification step snapshots again and compares against
`config-base.json` with every key added so far (the cumulative list is in each task).

---

### Task 1: Split `60-watchdog.toml` into the grouped files (MECHANICAL: pure move)

**Files:**
- Delete: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/60-watchdog.toml`
- Create: `.../defaultconfig.d/60-watchdog-site.toml`, `61-watchdog-intervals.toml`,
  `62-watchdog-timeouts.toml`, `63-watchdog-alerting.toml`, `65-watchdog-notifiers.toml`,
  `66-watchdog-repair.toml`
- Modify: `tests/test_watchdog_settings.py:45-49,119-140`
- Modify: `tests/test_deployed_companions.py:56-66`
- Modify: `tests/test_systemd_host.py:716-724`
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py:3` (module docstring)
- Modify: `src/soundtouch_watchdog/application/systemd_unit.py:65-66` (`DROPIN_NAME` comment)
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/config.py:257-259` (config-deploy help)
- Modify: `CONFIG.md:145-147,188-189,688` and a new section "Where each setting lives";
  `INSTALL.md:71,214-215`; `docs/examples/soundtouch-watchdog.env.example:14-15`; `CHANGELOG.md`

**Interfaces:**
- Consumes: nothing.
- Produces: the file names of "The grouping" table; `tests/test_watchdog_settings.py` gains
  `SHIPPED_GROUPS: dict[str, set[str]]` (file name to the dotted tables that hold a value in it)
  and `_watchdog_companions() -> list[Path]` (every `6*-watchdog*.toml`, sorted). Later tasks add
  their keys to the right file, and Task 8 adds `67-watchdog-service-manager.toml` to
  `SHIPPED_GROUPS` and to the deployed-companions list.

**Out of scope** - do NOT touch, though they look related:
- `64-watchdog-messages.toml` - already its own group (rank 33); its text stays byte-identical.
- `40-layered-config.toml`, `50-mail.toml`, `90-logging.toml` - not watchdog tables.
- Any model field or any value - this task moves text only; a changed value fails the invariant.
- `.github/` - template-managed.

**STOP conditions** - stop and report rather than improvise, if:
- the shipped `60-watchdog.toml` does not hold exactly the tables listed in the inventory;
- the config invariant check prints `DIFFERENT` with no key named;
- a test other than the ones listed above reads `60-watchdog.toml` by name;
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

In `tests/test_watchdog_settings.py`, replace `DEFAULTS_FILE` / `MESSAGES_FILE` (lines 48-49) with:

```python
#: Each shipped watchdog companion and the tables that hold a value in it: one file per group, and
#: every table in exactly one file, so the owner finds a setting by its group.
SHIPPED_GROUPS: dict[str, set[str]] = {
    "60-watchdog-site.toml": {"watchdog", "watchdog.admin", "watchdog.state"},
    "61-watchdog-intervals.toml": {"watchdog.intervals"},
    "62-watchdog-timeouts.toml": {"watchdog.timeouts"},
    "63-watchdog-alerting.toml": {"watchdog.thresholds", "watchdog.alerts"},
    "64-watchdog-messages.toml": {"watchdog.messages.email", "watchdog.messages.ntfy"},
    "65-watchdog-notifiers.toml": {"watchdog.ntfy", "watchdog.heartbeat"},
    "66-watchdog-repair.toml": {"watchdog.repair", "watchdog.repair.clock"},
}


def _watchdog_companions() -> list[Path]:
    return sorted(COMPANIONS_DIR.glob("6*-watchdog*.toml"))


def _tables_with_values(table: Mapping[str, Any], name: str = "") -> set[str]:
    # The dotted names of the tables that set at least one value; the document root has none.
    found = {name} if name and any(not isinstance(value, Mapping) for value in table.values()) else set()
    for key, value in table.items():
        if isinstance(value, Mapping):
            child = f"{name}.{key}" if name else key
            found |= _tables_with_values(cast("Mapping[str, Any]", value), child)
    return found


def _shipped_groups() -> dict[str, set[str]]:
    return {path.name: _tables_with_values(rtoml.load(path)) for path in _watchdog_companions()}
```

Replace the body of `test_the_shipped_defaults_file_states_every_setting_with_the_models_default`
(lines 119-124) so it merges every companion:

```python
def test_the_shipped_defaults_file_states_every_setting_with_the_models_default() -> None:
    # Every key is in a shipped file (they are the owner's reference), with the value the model
    # falls back to: a value changed in one place only would make `config` show one policy and
    # `serve` run another.
    merged: dict[str, Any] = {}
    for path in _watchdog_companions():
        merged = _merged(merged, rtoml.load(path)["watchdog"])
    assert _flat(merged) == _flat(WatchdogSettings().model_dump())
```

Add, below it:

```python
def test_each_watchdog_group_has_its_own_shipped_file() -> None:
    assert _shipped_groups() == SHIPPED_GROUPS


def test_no_table_is_shipped_in_two_files() -> None:
    # Judged on the files themselves, not on SHIPPED_GROUPS: a table split over two files would
    # make the owner edit one and miss the other.
    counted: dict[str, int] = {}
    for tables in _shipped_groups().values():
        for table in tables:
            counted[table] = counted.get(table, 0) + 1
    assert counted, "control: the shipped files set values"
    assert [table for table, count in counted.items() if count > 1] == []
```

(`_tables_with_values` returns dotted names such as `"watchdog.intervals"`; `"watchdog"` appears
only for the file that sets `service_url` and `clock_tolerance_s`. Before the split,
`test_no_table_is_shipped_in_two_files` passes on the current two files; the planted negative that
proves it can fail: copy `[watchdog.state]` into `61-watchdog-intervals.toml` after Step 3, run it,
require FAIL, remove the copy.)

In the clock-table test (line 129) and the messages test (line 137), read
`COMPANIONS_DIR / "66-watchdog-repair.toml"` and `COMPANIONS_DIR / "64-watchdog-messages.toml"`.

In `tests/test_deployed_companions.py:58-66`, pin the new list:

```python
    assert _COMPANIONS == [
        "40-layered-config.toml",
        "50-mail.toml",
        "60-watchdog-site.toml",
        "61-watchdog-intervals.toml",
        "62-watchdog-timeouts.toml",
        "63-watchdog-alerting.toml",
        "64-watchdog-messages.toml",
        "65-watchdog-notifiers.toml",
        "66-watchdog-repair.toml",
        "90-logging.toml",
    ]
```

In `tests/test_systemd_host.py:716-724`, the file that sets `[watchdog.state] directory = ""` is
now `60-watchdog-site.toml`: change the comment and both names on line 724.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_watchdog_settings.py tests/test_deployed_companions.py tests/test_systemd_host.py -q -k "group or shipped or companions or dropins_directory"`
Expected: FAIL - `test_each_watchdog_group_has_its_own_shipped_file` (the current files are
`60-watchdog.toml` and `64-watchdog-messages.toml`), `test_the_shipped_companions_are_found`, and
the systemd host test with `FileNotFoundError` for `60-watchdog-site.toml`.

- [ ] **Step 3: Split the file**

Move each table, with its comments verbatim, from `60-watchdog.toml` into its file of "The
grouping" table; then delete `60-watchdog.toml`. Header of `60-watchdog-site.toml`: the whole
current header (lines 1-29: env-variable naming, `.env`, precedence) with the title line
"Watchdog Configuration - the site: the AfterTouch service, its admin login and the state
directory". Every other new file starts with a four-line header in this form (title per file):

```toml
# ==============================================================================
# Watchdog intervals - how often the watchdog looks, and how long one look may take
# ==============================================================================
#
# Environment variables and .env keys are named as in 60-watchdog-site.toml, e.g.
#   SOUNDTOUCH_WATCHDOG___WATCHDOG__INTERVALS__SITE_PASS_S=900
#
```

Titles: `61` "Watchdog intervals - how often the watchdog looks, and how long one look may take";
`62` "Watchdog timeouts - how long one read may take, and how much it may read";
`63` "Watchdog alerting - when a fault becomes an alert, and how alerts are paced";
`65` "Watchdog notifiers - the ntfy channel and the dead-man heartbeat";
`66` "Watchdog repair - what the watchdog may set right, and how". Each example variable names a key
of its own file. Keep `[watchdog]` keys (`service_url`, `clock_tolerance_s`) in `60` above
`[watchdog.admin]` and `[watchdog.state]`. Every value stays on one line.

- [ ] **Step 4: Update the texts that name the file**

- `adapters/config/watchdog.py:3`: "...lives here and in the shipped ``6*-watchdog-*.toml``
  companions (one file per group, see CONFIG.md "Where each setting lives")..." - keep the rest of
  the sentence.
- `application/systemd_unit.py:65-66`: "sorts after every shipped default (``60-watchdog-site.toml``
  sets the directory empty), so its value is the one the layer keeps."
- `adapters/cli/commands/config.py:257-259` (config-deploy help): list `40-layered-config.toml`,
  `50-mail.toml`, `60-watchdog-site.toml` through `66-watchdog-repair.toml` and `90-logging.toml`.
- `CONFIG.md:145-147` and `:188-189`: the same list. `CONFIG.md:688`: "(shipped in
  `66-watchdog-repair.toml`)". Add after "## Default Configuration" a section:

```markdown
## Where each setting lives

| Shipped file                 | Tables                                                  |
|------------------------------|---------------------------------------------------------|
| `60-watchdog-site.toml`      | `[watchdog]`, `[watchdog.admin]`, `[watchdog.state]`    |
| `61-watchdog-intervals.toml` | `[watchdog.intervals]`                                  |
| `62-watchdog-timeouts.toml`  | `[watchdog.timeouts]`                                   |
| `63-watchdog-alerting.toml`  | `[watchdog.thresholds]`, `[watchdog.alerts]`            |
| `64-watchdog-messages.toml`  | `[watchdog.messages.email]`, `[watchdog.messages.ntfy]` |
| `65-watchdog-notifiers.toml` | `[watchdog.ntfy]`, `[watchdog.heartbeat]`               |
| `66-watchdog-repair.toml`    | `[watchdog.repair]`, `[watchdog.repair.clock]`          |

The file names group the settings; the table names are what a configuration, an environment
variable or `--set` addresses, so a value set in `config.toml` works whichever file ships it.
```

  Run the repo's table reformatter on CONFIG.md if the tell/table hooks ask for it
  (`bitranox:docs-md-table-formatting`).
- `INSTALL.md:71` and `:214-215`: "in the `6*-watchdog-*.toml` files under
  `src/soundtouch_watchdog/adapters/config/defaultconfig.d/` (CONFIG.md, "Where each setting
  lives", names the file of each table), and in the commented copies `config-deploy` writes into
  the layer's `config.d`". Below the `config-deploy` paragraph of "Running as a service", add the
  upgrade note: "Upgrading from a release that shipped one `60-watchdog.toml`: `config-deploy`
  leaves the old `config.d/60-watchdog.toml` in place. It sets nothing unless you uncommented a key
  in it; move any such key to `config.toml`, then delete the file."
- `docs/examples/soundtouch-watchdog.env.example:14-15`: "(the `6*-watchdog-*.toml` files for
  `[watchdog]`, 50-mail.toml for `[email]`)".
- `CHANGELOG.md` `[Unreleased]` `### Changed`:

```markdown
- **The shipped `[watchdog]` defaults are grouped**: `60-watchdog.toml` is split into
  `60-watchdog-site.toml`, `61-watchdog-intervals.toml`, `62-watchdog-timeouts.toml`,
  `63-watchdog-alerting.toml`, `65-watchdog-notifiers.toml` and `66-watchdog-repair.toml`. Every
  table and key keeps its name and value, so a `config.toml`, an environment variable and the
  `install-service` drop-in work unchanged. After an upgrade, `config-deploy` writes the new
  commented files beside the old `config.d/60-watchdog.toml` it wrote before, which it leaves in
  place: that file sets nothing unless you uncommented a key in it (such a key still applies); move
  any such key to `config.toml` and delete the file.
```

  (Q5 answered (b) or (c) changes this paragraph; see Q5.)

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_watchdog_settings.py tests/test_deployed_companions.py tests/test_systemd_host.py tests/test_systemd_unit.py tests/test_cli_config.py -q`
Expected: PASS. Then the gate of Global Constraints.

- [ ] **Step 6: Invariant check**

```bash
snapshot "$SCRATCH/config-task1.json"
python3 "$SCRATCH/config_diff.py" "$SCRATCH/config-base.json" "$SCRATCH/config-task1.json"
```
Expected: `SAME (after minus 0 new keys)`.

- [ ] **Step 7: Commit**

```bash
git add -A src/soundtouch_watchdog/adapters/config/defaultconfig.d tests/test_watchdog_settings.py \
  tests/test_deployed_companions.py tests/test_systemd_host.py \
  src/soundtouch_watchdog/adapters/config/watchdog.py src/soundtouch_watchdog/application/systemd_unit.py \
  src/soundtouch_watchdog/adapters/cli/commands/config.py CONFIG.md INSTALL.md \
  docs/examples/soundtouch-watchdog.env.example CHANGELOG.md
git commit -F "$SCRATCH/msg-task1.txt"
```
Message: `refactor(config): ship the [watchdog] defaults in one file per group (rank 32, task 1)`

---

### Task 2: Remove the drift defaults; pin `50-mail.toml` to `EmailConfig()` (JUDGMENT, mostly mechanical call-site edits)

**Files:**
- Create: `tests/test_config_drift.py`
- Modify: `src/soundtouch_watchdog/domain/classify.py:29,41,63,117` (drop `CLOCK_TOLERANCE_S` and
  the two defaults)
- Modify: `src/soundtouch_watchdog/domain/accept.py:37,111`
- Modify: `src/soundtouch_watchdog/adapters/speaker/reader.py:46`
- Modify: `src/soundtouch_watchdog/adapters/aftertouch/client.py:51`
- Modify: `src/soundtouch_watchdog/adapters/stream/prober.py:44-45`
- Modify (call sites relying on a default): `tests/test_classify.py`, `tests/test_accept*.py`,
  `tests/test_speaker_adapter.py:187,261,299`, `tests/test_ssh_clock.py:370,379`,
  `tests/test_aftertouch_adapter.py:29,88`, `tests/test_streams.py:44`,
  `tests/test_pass_deadlines.py:220,237,254,266,280`, and every further site pyright names
- Modify: `tests/test_mail.py` (the full `50-mail.toml` comparison)

**Interfaces:**
- Consumes: Task 1 (none of its names; sequenced only to keep one branch linear).
- Produces: `classify_site(site, *, now: int, clock_tolerance_s: int)`,
  `classify_speaker(reading, *, now: int, clock_tolerance_s: int)`,
  `accept_site(watch, site, *, now: int, clock_tolerance_s: int)`,
  `HttpSpeakerReader(client, *, port: int = SPEAKER_PORT, budget_s: float, clock=..., now=...)`,
  `AfterTouchClient(client, *, base_url: str, auth=None, call_budget_s: float, clock=...)`,
  `HttpStreamProber(client, *, max_bytes: int, budget_s: float, clock=...)`. Task 4 adds one
  required keyword each to the client and the prober.

**Out of scope** - do NOT touch, though they look related:
- `adapters/memory/clock.py:46` - a test fake's dataclass field, not a production default.
- `port: int = SPEAKER_PORT` in the reader - a protocol fact (B2 rule 3).
- `adapters/process.py` `timeout_s=COMMAND_TIMEOUT_S` - Q1 keeps it a constant.

**STOP conditions** - stop and report rather than improvise, if:
- a PRODUCTION caller (anything under `src/`) relies on one of these defaults;
- `load_email_config_from_dict(rtoml.load(<50-mail.toml>)) == EmailConfig()` is False on the
  unchanged file (then the shipped file and the library disagree today: report which keys);
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_config_drift.py`:

```python
"""A configured value has one default: the settings model's. Code that takes it has none of its own.

A second default in code drifts from the model unnoticed: a caller that forgets to pass the setting
runs on the code's number while `config` shows the model's.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable

import pytest

from soundtouch_watchdog.adapters.aftertouch.client import AfterTouchClient
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.adapters.stream.prober import HttpStreamProber
from soundtouch_watchdog.domain.accept import accept_site
from soundtouch_watchdog.domain.classify import classify_site, classify_speaker

_CONFIGURED: list[tuple[Callable[..., object], str]] = [
    (classify_site, "clock_tolerance_s"),
    (classify_speaker, "clock_tolerance_s"),
    (accept_site, "clock_tolerance_s"),
    (HttpSpeakerReader.__init__, "budget_s"),
    (AfterTouchClient.__init__, "call_budget_s"),
    (HttpStreamProber.__init__, "max_bytes"),
    (HttpStreamProber.__init__, "budget_s"),
]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("function", "parameter"), _CONFIGURED, ids=[f"{f.__qualname__}-{p}" for f, p in _CONFIGURED])
def test_a_configured_value_has_no_second_default_in_code(function: Callable[..., object], parameter: str) -> None:
    assert inspect.signature(function).parameters[parameter].default is inspect.Parameter.empty
```

In `tests/test_mail.py`, below `test_the_shipped_count_limits_and_deadline_load_as_the_library_defaults`:

```python
@pytest.mark.os_agnostic
def test_the_shipped_mail_file_loads_as_the_models_own_defaults() -> None:
    # Every [email] key the file writes, read as the loader reads it, is the default EmailConfig
    # (btx_lib_mail's ConfMail) falls back to: one changed in one place only would make `config`
    # show one policy and a send run another.
    shipped = rtoml.load(_SHIPPED_MAIL)
    assert shipped["email"], "control: the shipped file sets [email] values"
    assert load_email_config_from_dict(shipped) == EmailConfig()
```

(`EmailConfig` and `load_email_config_from_dict` are already imported in `test_mail.py`; add
`EmailConfig` to its import if pyright says it is missing.)

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_config_drift.py tests/test_mail.py -q -k "second_default or models_own_defaults"`
Expected: 7 FAIL in `test_config_drift.py` (each default is still there); the mail test PASSES on
the current file - prove it can fail with a mutation arm: change `timeout = 30.0` in
`50-mail.toml` to `31.0`, run it, require FAIL, restore the file (`git diff --exit-code -- src`
must then print nothing).

- [ ] **Step 3: Drop the defaults**

- `domain/classify.py`: delete `CLOCK_TOLERANCE_S = 3600` (line 41) and its `__all__` entry; write
  `clock_tolerance_s: int` in both signatures (`:63`, `:117`).
- `domain/accept.py:37`: import only `classify_site`; `:111`: `clock_tolerance_s: int`.
- `adapters/speaker/reader.py:46`: `budget_s: float,` (keyword-only, after `port`).
- `adapters/aftertouch/client.py:51`: `call_budget_s: float,`.
- `adapters/stream/prober.py:44-45`: `max_bytes: int,` and `budget_s: float,`.
- Update the docstrings' `Args:` where they state a default ("30 s by default" and the like).

- [ ] **Step 4: Fix the call sites pyright names**

Run `.venv/bin/pyright` and pass the value at each site it reports. Tests use the model's default,
never a retyped literal, so a test keeps following the model:

```python
from soundtouch_watchdog.adapters.config.watchdog import Timeouts, WatchdogSettings

LIMITS = Timeouts()
TOLERANCE_S = WatchdogSettings().clock_tolerance_s
...
HttpSpeakerReader(httpx2.Client(transport=httpx2.MockTransport(handle)), budget_s=LIMITS.speaker_budget_s)
AfterTouchClient(httpx2.Client(transport=...), base_url=BASE, auth=auth, call_budget_s=LIMITS.service_call_budget_s)
HttpStreamProber(httpx2.Client(transport=...), max_bytes=max_bytes, budget_s=LIMITS.stream_budget_s)
classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)
```

`tests/test_classify.py:11,126,135,140`: replace the imported `CLOCK_TOLERANCE_S` with
`TOLERANCE_S = WatchdogSettings().clock_tolerance_s`. A doctest that calls one of these functions
(`domain/accept.py:134`) passes `clock_tolerance_s=3600`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest -m "not integration" -q` and `.venv/bin/pytest --doctest-modules src -q`
Expected: PASS. Then the full gate.

- [ ] **Step 6: Invariant check**

`snapshot "$SCRATCH/config-task2.json"` and compare with `config-base.json`, no keys named.
Expected: `SAME (after minus 0 new keys)`.

- [ ] **Step 7: Commit**

Message: `refactor(config): a configured value has one default, the model's; pin 50-mail.toml to EmailConfig (rank 32, task 2)`

---

### Task 3: Intervals - `stale_after_site_intervals`, `lock_wait_margin_s` (JUDGMENT)

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py` (`Intervals`, `serve_config`
  `:1085-1107` and its docstring "plus 30 s")
- Modify: `src/soundtouch_watchdog/application/pass_guard.py:71,88-90,129-140`
- Modify: `src/soundtouch_watchdog/application/self_check.py:65,81,170-196,208,349,408,418-427`
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/self_check.py:106-117`
- Modify: `src/soundtouch_watchdog/composition/__init__.py:143`
- Modify: docstrings naming "plus 30 s": `application/serve.py:216-217`, `application/accept.py:57`,
  `application/pass_guard.py:22`
- Modify: `.../defaultconfig.d/61-watchdog-intervals.toml`, `CHANGELOG.md`
- Test: `tests/test_watchdog_settings.py`, `tests/test_cli_self_check.py`, `tests/test_serve_loop.py`,
  constructors of `SelfCheckConfig` in `tests/test_systemd_host.py:179,219,247` and
  `tests/test_cli_install_service.py:196,1393`

**Interfaces:**
- Consumes: Task 1's `61-watchdog-intervals.toml`.
- Produces: `Intervals.stale_after_site_intervals: int = Field(default=2, ge=2, le=1000)`,
  `Intervals.lock_wait_margin_s: int = Field(default=30, ge=5, le=600)`;
  `lock_wait_bound(pass_deadline_s: float, *, margin_s: float) -> float`;
  `SelfCheckConfig.stale_after_site_intervals: int` (required, keyword).

**Out of scope** - do NOT touch, though they look related:
- `LOCK_WAIT_SLICE_S`, `LOCK_WAITS_AFTER_A_PINGED_PASS`, `LOCK_WAITS_AFTER_A_FAILING_PASS`,
  `DUMP_BOUND_S` - internal slicing of the stop latency, not owner policy.
- `stop_latency_s` - it does not use the margin (`serve.py:325-328`); no unit figure moves here.

**STOP conditions** - stop and report rather than improvise, if:
- `lock_wait_bound` has a caller besides `adapters/config/watchdog.py:1106` and
  `composition/__init__.py:143` (grep `-w lock_wait_bound`);
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_watchdog_settings.py`:

```python
def test_the_lock_wait_follows_its_configured_margin() -> None:
    settings = _settings(intervals={"pass_deadline_s": 300, "lock_wait_margin_s": 45})
    assert serve_config(settings, notifiers=("email",)).lock_wait_s == 345


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stale_after_site_intervals", 1),
        ("stale_after_site_intervals", 1001),
        ("lock_wait_margin_s", 4),
        ("lock_wait_margin_s", 601),
    ],
)
def test_an_interval_tunable_out_of_range_is_refused_by_its_key(key: str, value: int) -> None:
    assert f"intervals.{key}" in _problems(intervals={key: value})
```

(Import `serve_config` from `soundtouch_watchdog.adapters.config.watchdog` if the module does not
yet.) The bounds: a stale limit of 1 would call every pass late that starts on time and runs a
second; 5 s is the least margin for a holder's exit after its deadline (its dump bound is 5 s).

`tests/test_cli_self_check.py`, after `test_a_stale_last_pass_is_reported`:

```python
def test_the_stale_limit_follows_its_configured_number_of_site_intervals(cli_runner: CliRunner, tmp_path: Path) -> None:
    data = _data(tmp_path, intervals={"stale_after_site_intervals": 3})

    def two_and_a_half_intervals_ago(state: StoredState) -> StoredState:
        return replace(state, watch=replace(state.watch, last_pass_at=NOW - 5 * SITE_PASS_S // 2))

    _saved(data, two_and_a_half_intervals_ago)
    assert _run(cli_runner, data, as_json=True).exit_code == 0
    _saved(data, lambda state: replace(state, watch=replace(state.watch, last_pass_at=NOW - 3 * SITE_PASS_S - 1)))
    result = _run(cli_runner, data)
    assert _problems(result) == [
        "problem:          the last completed pass started 1801 s ago, more than 3 site intervals of 600 s: "
        "serve is not running, or its passes fail"
    ]
```

(If `_saved` returns state with other problems at exit 0 in the first run, compare with the
healthy fixture the neighbouring tests use - `_healthy(state)` - and wrap both changes in it; read
the first 40 lines of the file's helpers before writing.)

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_watchdog_settings.py tests/test_cli_self_check.py -q -k "lock_wait_follows or interval_tunable or stale_limit_follows"`
Expected: FAIL - `extra inputs are not permitted` for both keys.

- [ ] **Step 3: Implement**

`adapters/config/watchdog.py`, `Intervals` (after `pass_deadline_s`):

```python
    stale_after_site_intervals: int = Field(default=2, ge=2, le=1000)
    lock_wait_margin_s: int = Field(default=30, ge=5, le=600)
```

Add to the `Intervals` docstring one sentence each: "``stale_after_site_intervals``: self-check
reports the last completed pass as stale once it is older than this many site intervals.
``lock_wait_margin_s``: added to a holder's pass deadline to bound a wait for the state lock; a
holder bounded by the same deadline has let go by then unless it is stuck past it."

`application/pass_guard.py`: delete `LOCK_WAIT_MARGIN_S` (and its `__all__` entry) and write

```python
def lock_wait_bound(pass_deadline_s: float, *, margin_s: float) -> float:
    """How long a wait for the state lock lasts: a holder's deadline plus the configured margin.

    Given the configured pass deadline it is the bound for a site read in one wave; a
    :class:`PassGuard` adds the budget of every further wave of the site it knows, so each of its
    waits is ``lock_wait_bound`` of the SCALED deadline (:meth:`DeadlineBudget.scaled_s`).

    Examples:
        >>> lock_wait_bound(300, margin_s=30)
        330
    """
    return pass_deadline_s + margin_s
```

Call sites: `serve_config` -> `lock_wait_bound(intervals.pass_deadline_s, margin_s=intervals.lock_wait_margin_s)`;
`composition/__init__.py:143` -> the same with `settings.intervals`.

`application/self_check.py`: delete `STALE_AFTER_SITE_INTERVALS` (and `__all__`); add
`stale_after_site_intervals: int` to `SelfCheckConfig` after `site_pass_s` (keyword-only class, so
no default needed), documented "How many site intervals old the last completed pass may be before
it is stale."; at `:408` use `config.stale_after_site_intervals * config.site_pass_s`; pass the
number into `_state_problems(summary, site_pass_s=..., stale_after=config.stale_after_site_intervals)`
and use it in the message at `:425`. `adapters/cli/commands/self_check.py:106`: pass
`stale_after_site_intervals=settings.intervals.stale_after_site_intervals`. Fix every other
`SelfCheckConfig(` construction pyright names with `stale_after_site_intervals=2`.

Update the docstrings that say "plus 30 s" to "plus ``intervals.lock_wait_margin_s``".

`61-watchdog-intervals.toml`, after `pass_deadline_s`:

```toml

# Purpose: self-check reports the last completed pass as stale once it is older than this many
#          site intervals (serve not running, or every pass failing)
# Type: integer, 2..1000
stale_after_site_intervals = 2

# Purpose: Added to a holder's pass deadline, in seconds, to bound a wait for the state lock
#          (serve's next pass, accept); a holder bounded by the same deadline has let go by then
# Type: integer, 5..600
lock_wait_margin_s = 30
```

CHANGELOG `### Added`: "`[watchdog.intervals] stale_after_site_intervals` (2) and
`lock_wait_margin_s` (30), formerly fixed in code."

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest -m "not integration" -q`, `.venv/bin/pytest --doctest-modules src -q`, then the gate.
Mutation arms (each must turn a new test RED, then restore): replace
`margin_s=intervals.lock_wait_margin_s` with `margin_s=30` in `serve_config`; replace
`config.stale_after_site_intervals` with `2` at `self_check.py:408`.

- [ ] **Step 5: Invariant check**

New keys so far: `watchdog.intervals.stale_after_site_intervals watchdog.intervals.lock_wait_margin_s`.
Expected: `SAME (after minus 2 new keys)`.

- [ ] **Step 6: Commit**

Message: `feat(config): stale_after_site_intervals and lock_wait_margin_s in [watchdog.intervals] (rank 32, task 3)`

---

### Task 4: Timeouts - `stream_max_redirects`, `service_max_bytes` (JUDGMENT)

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py:135-158` (`Timeouts`)
- Modify: `src/soundtouch_watchdog/adapters/stream/prober.py:25-27,41-52,67`
- Modify: `src/soundtouch_watchdog/adapters/aftertouch/client.py:25,29-30,46-60,162`
- Modify: `src/soundtouch_watchdog/adapters/site_access.py:63-75`
- Modify: `.../defaultconfig.d/62-watchdog-timeouts.toml`, `CHANGELOG.md`
- Test: `tests/test_streams.py`, `tests/test_pass_deadlines.py`, `tests/test_aftertouch_adapter.py:11,112-136`,
  `tests/test_site_access*.py` or the test that builds `site_opener` (find with grep `-w site_opener tests`)

**Interfaces:**
- Consumes: Task 2's required keywords.
- Produces: `Timeouts.stream_max_redirects: int = Field(default=5, ge=0, le=20)`,
  `Timeouts.service_max_bytes: int = Field(default=4_194_304, ge=65_536, le=67_108_864)`;
  `HttpStreamProber(client, *, max_bytes: int, max_redirects: int, budget_s: float, clock=...)`;
  `AfterTouchClient(client, *, base_url: str, auth=None, call_budget_s: float, max_body_bytes: int, clock=...)`.

**Out of scope** - do NOT touch, though they look related:
- `adapters/speaker/parse.py:30 MAX_BODY_BYTES` - a speaker's body is bounded by its firmware; a
  memory safety bound (B2 rule 3).
- `adapters/http_body.py` `read_capped` - takes its limit as an argument already.

**STOP conditions** - stop and report rather than improvise, if:
- `MAX_REDIRECTS` or `MAX_SERVICE_BODY_BYTES` has a reader besides the lines listed above;
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_pass_deadlines.py`, beside `test_a_redirect_loop_is_dead_after_a_few_hops`:

```python
@pytest.mark.parametrize("max_redirects", [0, 2])
def test_a_redirect_chain_follows_exactly_the_configured_number_of_hops(max_redirects: int) -> None:
    asked: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.path)
        return httpx2.Response(302, headers={"location": "/loop"})

    probe = HttpStreamProber(
        _client(handle),
        max_bytes=LIMITS.stream_max_bytes,
        max_redirects=max_redirects,
        budget_s=5.0,
        clock=ManualMonotonic(),
    ).probe("http://192.0.2.50/loop")
    assert probe.verdict is StreamVerdict.DEAD
    assert len(asked) == max_redirects + 1
```

`tests/test_aftertouch_adapter.py`: replace the `MAX_SERVICE_BODY_BYTES` import with
`LIMIT = Timeouts().service_max_bytes`, give `_client`/`_routes` a `max_body_bytes=LIMIT` keyword,
and add:

```python
def test_the_body_limit_follows_its_setting() -> None:
    body = b'{"success":true,"data":{}' + b" " * 70_000 + b"}"
    routes = {"/api/control/devices": (200, body)}
    with pytest.raises(ServiceUnavailableError, match="bytes"):
        _routes(routes, max_body_bytes=65_536).devices()
    assert _routes(routes, max_body_bytes=LIMIT).devices() is not None
```

(Read `_routes` first; if `devices()` refuses `data: {}` for another reason, use the smallest
valid devices body from the fixtures and pad it with spaces the same way.)

`tests/test_watchdog_settings.py`:

```python
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stream_max_redirects", -1),
        ("stream_max_redirects", 21),
        ("service_max_bytes", 65_535),
        ("service_max_bytes", 67_108_865),
    ],
)
def test_a_read_limit_out_of_range_is_refused_by_its_key(key: str, value: int) -> None:
    assert f"timeouts.{key}" in _problems(timeouts={key: value})
```

And one wiring test through the real `site_opener` (the production `open_site`): build settings
with `timeouts={"stream_max_redirects": 1}`, point a FakeSite stream at a redirect loop the way the
existing site-access tests do, run one station probe through `open_site(settings)`, and assert the
transport saw exactly 2 requests for that stream. (Find the pattern with
`grep -n "site_opener" tests/*.py`; reuse that file's fixtures; if no FakeSite route can answer a
302, STOP and report.)

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_pass_deadlines.py tests/test_aftertouch_adapter.py tests/test_watchdog_settings.py -q -k "configured_number_of_hops or limit_follows or read_limit"`
Expected: FAIL - unexpected keyword `max_redirects` / `max_body_bytes`, extra inputs refused.

- [ ] **Step 3: Implement**

`Timeouts` (after `max_parallel`):

```python
    stream_max_redirects: int = Field(default=5, ge=0, le=20)
    service_max_bytes: int = Field(default=4_194_304, ge=65_536, le=67_108_864)
```

with a docstring sentence each. `prober.py`: delete `MAX_REDIRECTS` (keep its comment's reason in
the `Timeouts` docstring and the TOML), store `self._max_redirects = max_redirects`, loop
`for _ in range(self._max_redirects + 1):`. `client.py`: delete `MAX_SERVICE_BODY_BYTES` and its
`__all__` entry, store `self._max_body_bytes`, read with `limit=self._max_body_bytes`.
`site_access.py`: pass `max_redirects=limits.stream_max_redirects` and
`max_body_bytes=limits.service_max_bytes`. Fix the test constructors pyright names (pass
`LIMITS.stream_max_redirects` / `LIMITS.service_max_bytes`).

`62-watchdog-timeouts.toml`: the bare `stream_max_bytes` / `max_parallel` lines get no comment
today; leave them as they are and add after them:

```toml

# Purpose: Redirects one stream probe follows before the station counts as dead; stations move
#          their endpoints once or twice, a longer chain is a loop, and every hop spends the same
#          stream_budget_s
# Type: integer, 0..20
stream_max_redirects = 5

# Purpose: The largest body, in bytes, one AfterTouch service call may return; the speaker list
#          is about 7 KB per speaker. A larger body fails the call (service-down)
# Type: integer, 65536..67108864
service_max_bytes = 4194304
```

CHANGELOG `### Added`: "`[watchdog.timeouts] stream_max_redirects` (5) and `service_max_bytes`
(4 MiB), formerly fixed in code."

- [ ] **Step 4: Run the tests to verify they pass**

Run the full unit suite, doctests, gate. Mutation arm: `site_access.py` passes
`max_redirects=5` instead of the setting; the wiring test must go RED.

- [ ] **Step 5: Invariant check**

New keys so far: Task 3's two plus `watchdog.timeouts.stream_max_redirects watchdog.timeouts.service_max_bytes`.
Expected: `SAME (after minus 4 new keys)`.

- [ ] **Step 6: Commit**

Message: `feat(config): stream_max_redirects and service_max_bytes in [watchdog.timeouts] (rank 32, task 4)`

---

### Task 5: Alerting - `failing_passes_reported_at`, `account_ending_chars` (JUDGMENT)

Written for Q3 = (a) `[watchdog.alerts] failing_passes_reported_at`. If the owner chooses (b),
the field goes into `Thresholds` as `failing_passes`, the TOML key into `[watchdog.thresholds]`,
and `tests/test_watchdog_settings.py:153-157` gains `| {"failing_passes"}` on its right side, with
a comment that it counts passes in a row that raise, not a finding kind.

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py:252-259` (`AlertSettings`),
  `pass_config` (`:1028-1063`), `serve_config` (`:1085-1107`)
- Modify: `src/soundtouch_watchdog/application/serve.py:69,164,187,207-227,931`
- Modify: `src/soundtouch_watchdog/application/watch_pass.py:95-121,372-377` (`PassConfig`, the context)
- Modify: `src/soundtouch_watchdog/domain/digest.py:37,76-97,129,241-249`
- Modify: `.../defaultconfig.d/63-watchdog-alerting.toml`, `CHANGELOG.md`
- Test: `tests/test_digest.py`, `tests/test_serve_loop.py`, `tests/test_watchdog_settings.py`, and
  every `DigestContext(` / `PassConfig(` / `ServeConfig(` construction pyright names

**Interfaces:**
- Consumes: Task 1's `63-watchdog-alerting.toml`.
- Produces: `AlertSettings.failing_passes_reported_at: int = Field(default=3, ge=1, le=1000)`,
  `AlertSettings.account_ending_chars: int = Field(default=4, ge=1, le=32)`;
  `ServeConfig.failing_passes_reported_at: int`; `PassConfig.account_ending_chars: int`;
  `DigestContext(site, accounts, account_ending_chars: int, tz=None, version_change=None)` (every caller passes it by keyword).

**Out of scope** - do NOT touch, though they look related:
- `[watchdog.messages.*] failing_passes` - the boolean switch of the report (rank 33).
- `Thresholds.notifier_failing` - counts failed deliveries, a finding kind's threshold.
- `FIELD_LIMIT` in `domain/digest.py` - a message-size safety bound.

**STOP conditions** - stop and report rather than improvise, if:
- `DigestContext` is built positionally past `accounts` anywhere (then the new field breaks it);
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_digest.py`:

```python
def test_an_account_shows_the_configured_number_of_last_characters() -> None:
    context = DigestContext(site="home", accounts=ACCOUNTS, account_ending_chars=6, tz=timezone.utc)
    message = compose_digest(_due(_alert(_short(KITCHEN, "Kitchen")), _alert(_short(HALL, "Hall"))), context)
    assert message is not None
    assert "Account ...8a1c3e" in message.body
    assert "Account ...7b9c0d" in message.body
```

(`ACCOUNT_A` ends `...8a1c3e`, `ACCOUNT_B` ends `...7b9c0d`; six characters already tell them
apart, so the width stays 6.) Update `CONTEXT` (line 36) to pass `account_ending_chars=4`.

`tests/test_serve_loop.py`, after `test_three_failing_passes_send_one_report_...`:

```python
def test_the_failing_report_is_sent_at_the_configured_number_of_passes(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    rig.settings = rig.settings.model_copy(
        update={"alerts": rig.settings.alerts.model_copy(update={"failing_passes_reported_at": 2})}
    )
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy, open_site=_failing_first(rig, 2, error="boom")).run(ClockedStop(rig.clock, waits=2))
    assert ntfy.sent[0].subject == "[home] soundtouch-watchdog: 2 passes failed in a row"
```

`tests/test_watchdog_settings.py`:

```python
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("failing_passes_reported_at", 0),
        ("failing_passes_reported_at", 1001),
        ("account_ending_chars", 0),
        ("account_ending_chars", 33),
    ],
)
def test_an_alerting_tunable_out_of_range_is_refused_by_its_key(key: str, value: int) -> None:
    assert f"alerts.{key}" in _problems(alerts={key: value})


def test_the_pass_and_the_loop_take_the_alerting_tunables_from_the_settings() -> None:
    settings = _settings(alerts={"failing_passes_reported_at": 5, "account_ending_chars": 7})
    assert serve_config(settings, notifiers=("email",)).failing_passes_reported_at == 5
    assert pass_config(settings, notifiers=("email",)).account_ending_chars == 7
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_digest.py tests/test_serve_loop.py tests/test_watchdog_settings.py -q -k "configured_number or alerting_tunable"`
Expected: FAIL - unexpected keyword `account_ending_chars`, extra inputs refused.

- [ ] **Step 3: Implement**

`AlertSettings` (after `confirm_hold_s`):

```python
    failing_passes_reported_at: int = Field(default=3, ge=1, le=1000)
    account_ending_chars: int = Field(default=4, ge=1, le=32)
```

`domain/digest.py`: delete `_SHORTEST_ACCOUNT_ENDING`; add `account_ending_chars: int` to
`DigestContext` right after `accounts` and before `tz` (document it: "The fewest last characters
of an account id a group label shows; more when two accounts end alike."); `_ending_width(accounts,
*, shortest: int)` starts at `shortest`; `compose_digest` passes `shortest=context.account_ending_chars`.
Fix the doctest at `:123` (`DigestContext(site="home", accounts={}, account_ending_chars=4)`).

`watch_pass.py`: `PassConfig.account_ending_chars: int` (documented); the context at `:372` passes
`account_ending_chars=this.config.account_ending_chars`. `pass_config` passes
`account_ending_chars=settings.alerts.account_ending_chars`.

`serve.py`: delete `FAILING_PASSES_REPORTED_AT` and its `__all__` entry; add
`failing_passes_reported_at: int` to `ServeConfig` ("Passes in a row that raise before ONE message
names the latest error."); `:931` reads `self._config.failing_passes_reported_at`; the module
docstring at `:69` says "At ``ServeConfig.failing_passes_reported_at`` passes in a row".
`serve_config` passes `failing_passes_reported_at=settings.alerts.failing_passes_reported_at`.

`63-watchdog-alerting.toml`, `[watchdog.alerts]`, after `confirm_hold_s`:

```toml

# Purpose: After this many passes in a row that fail (the watchdog itself in trouble), ONE
#          message names the latest error; [watchdog.messages.<notifier>] failing_passes switches
#          it per notifier
# Type: integer, 1..1000
failing_passes_reported_at = 3

# Purpose: How many last characters of an account id a message's group label shows; more when
#          two accounts end alike, so they stay apart
# Type: integer, 1..32
account_ending_chars = 4
```

CHANGELOG `### Added`: "`[watchdog.alerts] failing_passes_reported_at` (3) and
`account_ending_chars` (4), formerly fixed in code."

- [ ] **Step 4: Run the tests to verify they pass**

Full unit suite, doctests, gate. Mutation arms: `serve.py:931` compares with `3`;
`compose_digest` passes `shortest=4`. Each must turn a new test RED.

- [ ] **Step 5: Invariant check**

New keys so far: the four of Tasks 3-4 plus `watchdog.alerts.failing_passes_reported_at watchdog.alerts.account_ending_chars`.
Expected: `SAME (after minus 6 new keys)`.

- [ ] **Step 6: Commit**

Message: `feat(config): failing_passes_reported_at and account_ending_chars in [watchdog.alerts] (rank 32, task 5)`

---

### Task 6: Notifiers - ntfy priorities and tags (JUDGMENT)

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py:383-440` (`NtfySettings`)
- Modify: `src/soundtouch_watchdog/adapters/notifiers/ntfy.py:52-57,125-138`
- Modify: `.../defaultconfig.d/65-watchdog-notifiers.toml`, `CHANGELOG.md`
- Test: `tests/test_ntfy_notifier.py`, `tests/test_watchdog_settings.py`

**Interfaces:**
- Consumes: Task 1's `65-watchdog-notifiers.toml`.
- Produces: `NtfySettings.urgent_priority: int = Field(default=4, ge=1, le=5)`,
  `NtfySettings.default_priority: int = Field(default=3, ge=1, le=5)`,
  `NtfySettings.urgent_tags: tuple[str, ...] = ("warning",)`,
  `NtfySettings.default_tags: tuple[str, ...] = ("information_source",)`.

**Out of scope** - do NOT touch, though they look related:
- `_MAX_TITLE_BYTES`, `_MAX_MESSAGE_BYTES`, `_MAX_REQUEST_BYTES`, `_MAX_REPLY_BYTES` - protocol
  limits of ntfy and memory bounds (B2 rule 3).
- The email notifier - email has no priority or tag.

**STOP conditions** - stop and report rather than improvise, if:
- a configured tag of 5 x 64 characters makes `_payload` exceed `_MAX_REQUEST_BYTES` for an
  ordinary message (then the room computation needs a decision);
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_ntfy_notifier.py`:

```python
def test_the_priority_and_tags_follow_the_settings(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    settings = _settings(httpserver).model_copy(
        update={"urgent_priority": 5, "urgent_tags": ("rotating_light", "speaker")}
    )
    assert NtfyNotifier(settings).send(ALERT).ok
    published = orjson.loads(_published(httpserver).get_data())
    assert (published["priority"], published["tags"]) == (5, ["rotating_light", "speaker"])


def test_empty_tags_send_an_empty_list(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    settings = _settings(httpserver).model_copy(update={"default_priority": 2, "default_tags": ()})
    assert NtfyNotifier(settings).send(SUMMARY).ok
    published = orjson.loads(_published(httpserver).get_data())
    assert (published["priority"], published["tags"]) == (2, [])
```

`tests/test_watchdog_settings.py`:

```python
@pytest.mark.parametrize(
    ("ntfy", "key"),
    [
        ({"urgent_priority": 6}, "urgent_priority"),
        ({"default_priority": 0}, "default_priority"),
        ({"urgent_tags": ["a,b"]}, "urgent_tags"),
        ({"default_tags": [""]}, "default_tags"),
        ({"urgent_tags": ["x"] * 6}, "urgent_tags"),
        ({"default_tags": ["x" * 65]}, "default_tags"),
    ],
)
def test_an_ntfy_priority_or_tag_ntfy_cannot_take_is_refused_by_its_key(ntfy: dict[str, Any], key: str) -> None:
    assert f"ntfy.{key}" in _problems(ntfy=ntfy)
```

(`model_copy(update=...)` skips validation; the settings tests above cover the validators, the
notifier tests only the payload.)

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_ntfy_notifier.py tests/test_watchdog_settings.py -q -k "follow_the_settings or empty_tags or cannot_take"`
Expected: FAIL - priority stays 4 / tags `["warning"]`; extra inputs refused.

- [ ] **Step 3: Implement**

`NtfySettings` (after `timeout_s`), with a module constant `_NTFY_TAG = re.compile(r"[A-Za-z0-9_+-]{1,64}")`
and `_NTFY_TAGS_MAX = 5` beside `_NTFY_TOPIC`:

```python
urgent_priority: int = Field(default=4, ge=1, le=5)
default_priority: int = Field(default=3, ge=1, le=5)
urgent_tags: tuple[str, ...] = ("warning",)
default_tags: tuple[str, ...] = ("information_source",)


@field_validator("urgent_tags", "default_tags")
@classmethod
def _ntfy_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
    # A tag is an emoji short code (warning) or a word ntfy shows as text; a comma would split it.
    if len(value) > _NTFY_TAGS_MAX or not all(_NTFY_TAG.fullmatch(tag) for tag in value):
        raise ValueError(
            f"must be at most {_NTFY_TAGS_MAX} tags, each 1..64 characters of A-Z, a-z, 0-9, '_', '+' and '-'"
        )
    return value
```

`ntfy.py`: delete `_URGENT_PRIORITY`, `_DEFAULT_PRIORITY`, `_URGENT_TAGS`, `_DEFAULT_TAGS` (and
their comment line); in `_payload`:

```python
        "priority": settings.urgent_priority if message.urgent else settings.default_priority,
        "tags": list(settings.urgent_tags if message.urgent else settings.default_tags),
```

`65-watchdog-notifiers.toml`, `[watchdog.ntfy]`, after `timeout_s`:

```toml

# Purpose: ntfy priority of an alert or another urgent message (1 min .. 5 max; 4 "high" makes a
#          phone sound), and of every other message (3 "default")
# Type: integer, 1..5
urgent_priority = 4
default_priority = 3

# Purpose: ntfy tags of an urgent message and of every other one: an emoji short code such as
#          "warning" shows as that emoji, any other word as text
# Type: list of at most 5 strings, each 1..64 characters of A-Z, a-z, 0-9, '_', '+' and '-'
urgent_tags = ["warning"]
default_tags = ["information_source"]
```

CHANGELOG `### Added`: "`[watchdog.ntfy] urgent_priority`, `default_priority`, `urgent_tags`
and `default_tags`, formerly fixed in code."

- [ ] **Step 4: Run the tests to verify they pass**

Full unit suite, doctests, gate. Mutation arm: `_payload` sends `4` for urgent; the first new test
must go RED.

- [ ] **Step 5: Invariant check**

New keys so far: the six of Tasks 3-5 plus
`watchdog.ntfy.urgent_priority watchdog.ntfy.default_priority watchdog.ntfy.urgent_tags watchdog.ntfy.default_tags`.
Expected: `SAME (after minus 10 new keys)`.

- [ ] **Step 6: Commit**

Message: `feat(config): ntfy priorities and tags in [watchdog.ntfy] (rank 32, task 6)`

---

### Task 7: Repair - `resolve_budget_s` (JUDGMENT)

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py:115,485-517,560-583,650-677,1199-1202,1335-1352`
- Modify: `.../defaultconfig.d/66-watchdog-repair.toml`, `CHANGELOG.md`
- Test: `tests/test_repair_settings.py`

**Interfaces:**
- Consumes: Task 1's `66-watchdog-repair.toml`.
- Produces: `RepairSettings.resolve_budget_s: float = Field(default=12.0, gt=0, le=60)`, declared
  BEFORE `speaker_service_url` (its validator reads it from `info.data`);
  `resolve_host(host, *, lookup: Callable[[str, None], Sequence[tuple[Any, ...]]] | None = None, budget_s: float) -> tuple[str, ...]`.

**Out of scope** - do NOT touch, though they look related:
- The `Resolve` alias (`Callable[[str], Sequence[str]]`) and the test resolver in
  `composition/__init__.py:300-310` - a context resolver replaces the lookup entirely and has no
  budget to honour.
- `_VERIFY_ROUNDS_MAX`, `_VERIFY_AFTER_MAX_S` - validation bounds.

**STOP conditions** - stop and report rather than improvise, if:
- `resolve_host` has a production caller besides `_resolver`;
- moving `resolve_budget_s` above `speaker_service_url` changes any refusal text a test pins;
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_repair_settings.py` (the resolver is the network edge, so it is replaced at
`socket.getaddrinfo`, the one global this cannot inject):

```python
def test_a_name_lookup_gives_up_after_the_configured_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    released = threading.Event()

    def hanging(host: str, port: None) -> list[tuple[Any, ...]]:
        released.wait(10)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", hanging)
    started = time.monotonic()
    try:
        with pytest.raises(SettingsTryAgainError) as refused:
            load_watchdog_settings(
                # The deadline must cover a slow pass plus repair_budget_s (346 at the defaults)
                # while repair is on, or the refusal is a 78 beside the unanswered lookup.
                {
                    "watchdog": {
                        "service_url": "http://192.0.2.10:8000",
                        "intervals": {"pass_deadline_s": 400},
                        "alerts": {"confirm_hold_s": 300},
                        "repair": {
                            "enabled": True,
                            "resolve_budget_s": 0.5,
                            "speaker_service_url": "http://aftertouch.lan:8000",
                        },
                    }
                }
            )
    finally:
        released.set()
    assert time.monotonic() - started < 5
    assert "no answer within 0.5 s" in str(refused.value)


@pytest.mark.parametrize("value", [0, 60.5])
def test_a_resolve_budget_out_of_range_is_refused_by_its_key(value: float) -> None:
    with pytest.raises(ValidationError, match=r"repair\.resolve_budget_s"):
        load_watchdog_settings(
            {"watchdog": {"service_url": "http://192.0.2.10:8000", "repair": {"resolve_budget_s": value}}}
        )
```

(Copy the minimal enabled-repair settings from a neighbouring test in this file if the dict above
misses a key the repair validators require; read the file's existing hanging-lookup test at
`:720-730` first.) Before the change the hanging lookup returns `[]` after 10 s inside the 12 s
budget: no `SettingsTryAgainError`, and the elapsed time fails too.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_repair_settings.py -q -k "configured_budget or resolve_budget_out"`
Expected: FAIL - extra input `resolve_budget_s` refused.

- [ ] **Step 3: Implement**

- Delete `_RESOLVE_BUDGET_S` (`:115`).
- `resolve_host`: `lookup: Callable[[str, None], Sequence[tuple[Any, ...]]] | None = None,
  budget_s: float,`; first line of the body `chosen = socket.getaddrinfo if lookup is None else lookup`
  (resolved at call time, so the network edge is reachable), passed to `_lookup`. Doctest:
  `resolve_host("192.0.2.10", budget_s=12.0)`.
- `RepairSettings`: `resolve_budget_s: float = Field(default=12.0, gt=0, le=60)` placed directly
  above `speaker_service_url`; class docstring sentence: "``resolve_budget_s``: how long the load
  waits for ``speaker_service_url``'s name to resolve before it counts the lookup as unanswered
  (exit 75)."
- `_resolver(info)` returns the context resolver when one is set, else
  `functools.partial(resolve_host, budget_s=budget)` where
  `budget = cast("float", info.data["resolve_budget_s"])`; in `_a_host_the_speakers_can_follow`,
  resolve only when `"resolve_budget_s" in info.data` (a refused budget is already a refusal, so no
  settings come out unchecked).
- `_resolved_reason(host, resolve, *, budget_s: float, unanswered)` formats
  `{"budget": f"{budget_s:g}"}`; the call site passes `budget_s=info.data["resolve_budget_s"]`.
- Fix the existing `resolve_host(...)` calls in `tests/test_repair_settings.py:684,700,715,728`
  with `budget_s=` (12.0, or the value they test).

`66-watchdog-repair.toml`, `[watchdog.repair]`, directly above `speaker_service_url`:

```toml
# Purpose: How long the load waits, in seconds, for speaker_service_url's name to resolve; no
#          answer by then counts as a lookup the resolver could not answer (exit 75, restarted)
# Type: float, > 0 and <= 60
resolve_budget_s = 12.0

```

CHANGELOG `### Added`: "`[watchdog.repair] resolve_budget_s` (12 s), formerly fixed in code."

- [ ] **Step 4: Run the tests to verify they pass**

Full unit suite, doctests, gate. Mutation arm: `_resolver` builds `partial(resolve_host, budget_s=12.0)`;
the first new test must go RED.

- [ ] **Step 5: Invariant check**

New keys so far: the ten of Tasks 3-6 plus `watchdog.repair.resolve_budget_s`.
Expected: `SAME (after minus 11 new keys)`.

- [ ] **Step 6: Commit**

Message: `feat(config): resolve_budget_s in [watchdog.repair] (rank 32, task 7)`

---

### Task 8: Service manager - `restart_sec_s`, `stop_margin_s` (JUDGMENT)

Written for Q1 = (a) keep `COMMAND_TIMEOUT_S` a constant and Q2 = (a) `[watchdog.service_manager]`.
If Q2 is answered (b), substitute `service` for `service_manager` in every name below (section,
model `ServiceSettings`, file `67-watchdog-service.toml`). If Q1 is answered (b), STOP after this
task and ask for a separate task brief: exposing it means threading a timeout through the
`InstallPorts` command runners, which are built before any setting is read.

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py` (new `ServiceManagerSettings`,
  `WatchdogSettings.service_manager`, `__all__`)
- Modify: `src/soundtouch_watchdog/application/systemd_unit.py:44-45,68-76,140-160,196-203,262-268`
- Modify: `src/soundtouch_watchdog/application/install_service.py:350-358` and the `InstallRequest`
  that carries the stop (find with `grep -n "class InstallRequest" -A30`)
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/install_service.py:172-183`
- Create: `.../defaultconfig.d/67-watchdog-service-manager.toml`
- Modify: `tests/test_watchdog_settings.py` (`SHIPPED_GROUPS`), `tests/test_deployed_companions.py`
  (the list), `tests/test_systemd_unit.py:25-26,117,145,190-191`
- Modify: `INSTALL.md:268-280` (the unit example comment), `docs/examples/compose.yaml:120-129`,
  `src/soundtouch_watchdog/application/unit_status.py:5` (docstring), `CONFIG.md` "Where each
  setting lives", `CHANGELOG.md`

**Interfaces:**
- Consumes: Task 1's `SHIPPED_GROUPS` and companion list.
- Produces: `ServiceManagerSettings(restart_sec_s: int = Field(default=60, ge=1, le=3600),
  stop_margin_s: int = Field(default=60, ge=35, le=600))`;
  `timeout_stop_s(stop_latency_s: float, *, margin_s: int) -> int`;
  `UnitSpec.restart_sec_s: int`, `UnitSpec.stop_margin_s: int`.

**Out of scope** - do NOT touch, though they look related:
- `adapters/process.py COMMAND_TIMEOUT_S` and `adapters/systemd/host.py CHECK_RUNTIME_MAX_S` - Q1.
- `stop_latency_s` / `serve_stop_sizing` - the latency itself does not change; only the margin
  added to it moves.
- `docs/examples/compose.yaml`'s `stop_grace_period: 441s` value - correct at the defaults.

**STOP conditions** - stop and report rather than improvise, if:
- install-service takes the margin or the restart delay from anywhere but the settings it loads
  itself (`settings_or_exit` in `adapters/cli/commands/install_service.py`);
- `unit_settings_match` stops reporting a changed `RestartSec=` line as a change;
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_systemd_unit.py` (replace the constant imports at `:25-26` with the model default):

```python
DEFAULTS = ServiceManagerSettings()


def test_the_unit_restarts_after_the_configured_delay_and_stops_with_the_configured_margin() -> None:
    spec = replace(_spec(), restart_sec_s=90, stop_margin_s=120, timeout_stop_s=timeout_stop_s(381.0, margin_s=120))
    text = render_unit(spec)
    assert "RestartSec=90" in text.splitlines()
    assert "TimeoutStopSec=501" in text.splitlines()
    assert "# plus 120 s for a name lookup no budget interrupts: a stop lets the running pass finish" in text


def test_the_stop_timeout_adds_the_margin_in_whole_seconds() -> None:
    assert timeout_stop_s(381.0, margin_s=DEFAULTS.stop_margin_s) == 381 + DEFAULTS.stop_margin_s
    assert timeout_stop_s(381.2, margin_s=DEFAULTS.stop_margin_s) == 382 + DEFAULTS.stop_margin_s
```

(`_spec()` is the file's existing UnitSpec builder - read lines 1-120 and use its real name; the
tests at `:117`, `:145`, `:190-191` switch from `RESTART_SEC_S` / `STOP_MARGIN_S` to
`DEFAULTS.restart_sec_s` / `DEFAULTS.stop_margin_s`.)

`tests/test_watchdog_settings.py`: add `"67-watchdog-service-manager.toml": {"watchdog.service_manager"}`
to `SHIPPED_GROUPS`, and

```python
@pytest.mark.parametrize(
    ("key", "value"),
    [("restart_sec_s", 0), ("restart_sec_s", 3601), ("stop_margin_s", 34), ("stop_margin_s", 601)],
)
def test_a_service_manager_setting_out_of_range_is_refused_by_its_key(key: str, value: int) -> None:
    assert f"service_manager.{key}" in _problems(service_manager={key: value})
```

`tests/test_deployed_companions.py`: insert `"67-watchdog-service-manager.toml"` after
`"66-watchdog-repair.toml"`.

One CLI test through `install-service --print` with
`service_manager = {restart_sec_s = 90}` in the configuration, asserting `RestartSec=90` in the
printed unit (find the existing `--print` test in `tests/test_cli_install_service.py` with
`grep -n '"--print"'` and copy its arrangement).

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_systemd_unit.py tests/test_watchdog_settings.py tests/test_deployed_companions.py tests/test_cli_install_service.py -q -k "configured_delay or whole_seconds or service_manager or companions or group or print"`
Expected: FAIL - `ServiceManagerSettings` does not exist, unexpected keyword `margin_s`, the
companion list and `SHIPPED_GROUPS` miss `67`.

- [ ] **Step 3: Implement**

`adapters/config/watchdog.py`:

```python
class ServiceManagerSettings(BaseModel, frozen=True, extra="forbid"):
    """How the service manager runs ``serve``: the unit ``install-service`` writes, and the stop
    timeout the Compose example derives the same way.

    ``restart_sec_s`` is long enough not to hammer a mail relay or an ntfy server that refused the
    start message (exit 75), short enough that a host whose network came up late is watched soon.
    ``stop_margin_s`` is added to the longest stop of ``serve`` for ``TimeoutStopSec``: a name
    lookup no budget interrupts (the glibc resolver gives up after 5 s x 2 tries x up to 3 name
    servers = 30 s), the deadline's traceback dump (5 s) and the interpreter's exit; hence at
    least 35.
    """

    restart_sec_s: int = Field(default=60, ge=1, le=3600)
    stop_margin_s: int = Field(default=60, ge=35, le=600)
```

`WatchdogSettings`: `service_manager: ServiceManagerSettings = Field(default_factory=ServiceManagerSettings)`
after `repair`; add the class to `__all__`.

`application/systemd_unit.py`: delete `STOP_MARGIN_S`, `RESTART_SEC_S` and their `__all__`
entries; `UnitSpec` gains `restart_sec_s: int` and `stop_margin_s: int` (documented);
`timeout_stop_s(stop_latency_s, *, margin_s)` returns `math.ceil(stop_latency_s) + margin_s`
(doctest `timeout_stop_s(381.0, margin_s=60)` -> `441`); `render_unit` writes
`f"RestartSec={spec.restart_sec_s}"` and `f"# plus {spec.stop_margin_s} s for a name lookup..."`.

`application/install_service.py:351`: `timeout_stop_s(stop.latency_s, margin_s=...)` with the
margin carried in from the settings: add `service_manager: ServiceManagerSettings`-derived ints to
the request the CLI builds (`InstallRequest` gains `restart_sec_s: int` and `stop_margin_s: int`),
set in `adapters/cli/commands/install_service.py:172-183` from `settings.service_manager`, and
carried through `_unsized` / `_sized` into `UnitSpec`. (The application layer must not import the
adapter's settings model: pass the two ints.)

`67-watchdog-service-manager.toml`:

```toml
# ==============================================================================
# Watchdog service manager - how systemd (install-service) or Compose runs serve
# ==============================================================================
#
# Environment variables and .env keys are named as in 60-watchdog-site.toml, e.g.
#   SOUNDTOUCH_WATCHDOG___WATCHDOG__SERVICE_MANAGER__RESTART_SEC_S=120
#
# install-service reads these when it writes the unit: run it again after changing them.
#
[watchdog.service_manager]
# Purpose: How long systemd waits, in seconds, before it restarts a failed serve (RestartSec=)
# Type: integer, 1..3600
restart_sec_s = 60

# Purpose: Added to serve's longest stop for the unit's TimeoutStopSec= (and the Compose
#          example's stop_grace_period): a name lookup no budget interrupts, the deadline's
#          traceback dump and the interpreter's exit
# Type: integer, 35..600
stop_margin_s = 60
```

Docs: `INSTALL.md:278`'s comment reads "plus 60 s (`[watchdog.service_manager] stop_margin_s`)
for a name lookup..."; add one sentence below the unit example naming both keys and that
install-service must run again after a change. `docs/examples/compose.yaml:121-128`: "plus
watchdog.service_manager.stop_margin_s (60 s by default), the margin install-service also adds",
and "set stop_grace_period to data.stop_latency.seconds + stop_margin_s, rounded up".
`unit_status.py:5`: "restarts every ``RestartSec`` (``[watchdog.service_manager] restart_sec_s``)".
CONFIG.md table: add the `67-watchdog-service-manager.toml` row. CHANGELOG `### Added`:
"`[watchdog.service_manager] restart_sec_s` and `stop_margin_s` (60 s each), which
`install-service` writes into the unit as `RestartSec=` and the margin of `TimeoutStopSec=`;
formerly fixed in code. Run `install-service` again after changing them."

- [ ] **Step 4: Run the tests to verify they pass**

Full unit suite, doctests, gate. Mutation arms: `render_unit` writes `RestartSec=60`; the CLI
passes `stop_margin_s=60`. Each must turn a new test RED.

- [ ] **Step 5: Invariant check**

New keys so far: the eleven of Tasks 3-7 plus the whole table `watchdog.service_manager`.
Expected: `SAME (after minus 12 new keys)`.

- [ ] **Step 6: Commit**

Message: `feat(config): restart_sec_s and stop_margin_s in [watchdog.service_manager] (rank 32, task 8)`

---

### Task 9 (only if Q4 = expose): Clock repair - `fallback_server` (JUDGMENT)

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py:442-473` (`ClockRepairSettings`)
- Modify: `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py:14,35,37-38,97-102`
- Modify: `.../defaultconfig.d/66-watchdog-repair.toml`, `CONFIG.md` "Repair: the speaker clock",
  `CHANGELOG.md` (the clock repair entry names `pool.ntp.org`: add "by default")
- Test: `tests/test_ssh_clock.py`, `tests/test_watchdog_settings.py`

**Interfaces:**
- Consumes: Task 7's `66-watchdog-repair.toml` (sequenced after it).
- Produces: `ClockRepairSettings.fallback_server: str = "pool.ntp.org"` (`""` = none), validated by
  `_shell_safe_host` when not empty.

**Out of scope** - do NOT touch, though they look related:
- The gateway step and `GATEWAY_TIMEOUT_S`; `_SSH_OPTIONS` - safety bounds and firmware facts.

**STOP conditions** - stop and report rather than improvise, if:
- `FALLBACK_SOURCE` is read anywhere besides `SshClockSetter.sources` and the docs;
- a verification step fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

`tests/test_ssh_clock.py` (read how the file builds an `SshClockSetter` with a recording runner and
a gateway answer; use those helpers):

```python
def test_the_fallback_server_follows_the_settings_and_empty_means_none(tmp_path: Path) -> None:
    own = ClockRepairSettings(ntp_servers=("192.0.2.123",), fallback_server="time.example.com")
    none = ClockRepairSettings(ntp_servers=("192.0.2.123",), fallback_server="")
    assert _setter(own, tmp_path, gateway=None).sources() == ("192.0.2.123", "time.example.com")
    assert _setter(none, tmp_path, gateway=None).sources() == ("192.0.2.123",)
```

(`_setter` stands for the file's existing builder; use its real name and arguments.)

`tests/test_watchdog_settings.py`:

```python
def test_a_fallback_server_a_shell_could_read_as_more_is_refused() -> None:
    assert "repair.clock.fallback_server" in _problems(repair={"clock": {"fallback_server": "a;b"}})
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_ssh_clock.py tests/test_watchdog_settings.py -q -k "fallback"`
Expected: FAIL - extra input `fallback_server`.

- [ ] **Step 3: Implement**

`ClockRepairSettings`: `fallback_server: str = "pool.ntp.org"` and a validator
`if value and not _shell_safe_host(value): raise ValueError("must be empty, an IP address or a host name of letters, digits, '.' and '-', not starting with '-': it is passed to a shell on the speaker")`.
Class docstring: "...before this host's default gateway and ``fallback_server``."
`ssh_clock.py`: delete `FALLBACK_SOURCE` (and `__all__`), `sources()` uses
`*((self._settings.fallback_server,) if self._settings.fallback_server else ())`; docstrings say
"then ``fallback_server``".

`66-watchdog-repair.toml`, `[watchdog.repair.clock]`, after `ntp_servers`:

```toml

# Purpose: The time server tried last, after ntp_servers and this host's default gateway; empty =
#          none (a site whose speakers must not reach the internet)
# Type: string, empty, an IP address or a host name of letters, digits, '.' and '-'
fallback_server = "pool.ntp.org"
```

Update `tests/test_watchdog_settings.py:127-131`'s pinned clock table with
`"fallback_server": "pool.ntp.org"`.

- [ ] **Step 4: Run the tests to verify they pass**

Full unit suite, doctests, gate.

- [ ] **Step 5: Invariant check**

New keys so far: the twelve of Tasks 3-8 plus `watchdog.repair.clock.fallback_server`.
Expected: `SAME (after minus 13 new keys)`.

- [ ] **Step 6: Commit**

Message: `feat(config): fallback_server in [watchdog.repair.clock] (rank 32, task 9)`

---

## Final verification (after the last task)

- [ ] `make test` in the worktree (bmk). Commit any bmk churn it leaves (Makefile, raised floors)
  as its own commit. A failing pytest stops bmk before the coverage floor: report that floor
  UNMEASURED, never passed.
- [ ] `config-deploy` end to end in a scratch app root: `LIB_LAYERED_CONFIG_ETC=$SCRATCH/deploy
  "$WT/.venv/bin/soundtouch-watchdog" config-deploy --target app`, then list
  `$SCRATCH/deploy/soundtouch-watchdog/config.d/`: every file of "The grouping" table is there, and
  `python3 -c` with `rtoml` over each shows no active key.
- [ ] `grep -rnw 'FAILING_PASSES_REPORTED_AT\|STALE_AFTER_SITE_INTERVALS\|_RESOLVE_BUDGET_S\|RESTART_SEC_S\|STOP_MARGIN_S\|LOCK_WAIT_MARGIN_S\|_URGENT_PRIORITY\|_DEFAULT_PRIORITY\|_URGENT_TAGS\|_DEFAULT_TAGS\|_SHORTEST_ACCOUNT_ENDING\|MAX_REDIRECTS\|MAX_SERVICE_BODY_BYTES\|CLOCK_TOLERANCE_S' src tests`
  prints nothing (`-w` keeps `COMMAND_TIMEOUT_S`, `MAX_BODY_BYTES` and `GATEWAY_TIMEOUT_S` out;
  add `FALLBACK_SOURCE` when Task 9 ran). Prove the grep with a planted positive: it prints the
  line when one name is written back into a scratch copy.
- [ ] `grep -rn '60-watchdog\.toml' src tests CONFIG.md INSTALL.md README.md docs/examples`
  prints only the upgrade sentence Task 1 wrote into INSTALL.md (none in `src` or `tests`).
- [ ] Request the whole-branch review (`bitranox:process-review-requesting-code-review`) before
  merging into main.

## Open questions for the owner

**Q1. `COMMAND_TIMEOUT_S` (120 s, `adapters/process.py:21`): expose it or keep it?**
B2 listed it as `[watchdog.service] command_timeout_s`. Since then rank 29 moved it into
`adapters/process.py`, where it is only the default of `run_command`; it bounds the `systemctl` and
`systemd-run` calls of `install-service`, and the sandboxed self-check's `RuntimeMaxSec`
(`CHECK_RUNTIME_MAX_S = 110`) derives from it.
- (a) Keep it a constant. Upside: no change to the install ports, which are built before any
  setting is read (`production_install_ports()` runs `systemctl --version` at construction), so a
  setting could never cover every call anyway; it is a safety bound of a one-off root command, which
  B2's own rule keeps in code. Downside: one number from B2's list stays fixed; a host whose sandboxed
  self-check needs more than 110 s cannot be helped without a release.
- (b) Expose it as `[watchdog.service_manager] command_timeout_s`. Upside: matches B2 and the
  request's "all". Downside: `SystemctlCommand` and `SandboxedSelfCheck` must take the timeout per
  call, the `InstallPorts` protocol changes, and the version probe still runs on the constant.
- Recommendation: (a), because the setting cannot cover the first call it would govern and nothing
  observed has come near the bound.

**Q2. The new section's name: `[watchdog.service]` (B2) or `[watchdog.service_manager]`?**
- (a) `[watchdog.service_manager]`, file `67-watchdog-service-manager.toml`. Upside: "service"
  means the AfterTouch service everywhere else (`service_url`, `timeouts.service_s`,
  `service_down`); "service manager" is the code's own word for systemd or Compose. Downside: a
  longer environment variable (`..._SERVICE_MANAGER__RESTART_SEC_S`).
- (b) `[watchdog.service]` as B2 wrote. Upside: short, as designed. Downside: `[watchdog.service]
  restart_sec_s` reads as restarting AfterTouch.
- Recommendation: (a), because a key that reads as acting on the speakers' service invites the
  wrong edit.

**Q3. Where the failing-passes count goes.**
- (a) `[watchdog.alerts] failing_passes_reported_at = 3`. Upside: `[watchdog.thresholds]` stays
  "one key per finding kind", which a test pins and the env-variable naming relies on; the name
  cannot be confused with the boolean `[watchdog.messages.*] failing_passes`. Both tables ship in
  `63-watchdog-alerting.toml`, so it sits next to the thresholds anyway. Downside: differs from B2.
- (b) `[watchdog.thresholds] failing_passes = 3` as B2 wrote. Upside: next to the other counts.
  Downside: the first threshold key that is not a finding kind (the pinning test must be widened),
  and the same key name as the message switch with another meaning.
- Recommendation: (a), because the same name with two meanings in neighbouring files is the
  likelier misconfiguration.

**Q4. The clock repair's last time source `pool.ntp.org` (`ssh_clock.py:38`): expose it?**
New since B2 (rank 29). The order is `ntp_servers`, then this host's default gateway, then
`pool.ntp.org`.
- (a) Expose `[watchdog.repair.clock] fallback_server = "pool.ntp.org"`, empty = none (Task 9).
  Upside: a site whose speakers must not reach the internet, or that prefers a regional pool, can
  say so, which the request covers. Downside: one more key; a wrong value costs one failed ssh call
  per attempt.
- (b) Keep it a constant. Upside: nothing to build; `ntp_servers` already puts preferred servers
  first. Downside: the fallback cannot be switched off.
- Recommendation: (a), because it is cheap (one validated field reusing the `ntp_servers` check)
  and the only way to keep the repair from reaching out to the internet.

**Q5. The old `config.d/60-watchdog.toml` a previous `config-deploy` wrote.**
After an upgrade it stays beside the new files: commented out, it sets nothing; a key an owner
uncommented in it still applies, because the section names did not change.
- (a) Document it (CHANGELOG and INSTALL say: move any uncommented key to `config.toml`, then delete
  the file). Upside: nothing can drop an owner's setting. Downside: an inert stale file stays until
  someone reads the note.
- (b) `config-deploy` deletes it when its bytes equal the commented form of a former release's
  file. Upside: tidy. Downside: needs the old file's hash in the package, and a file an owner edited
  is still left.
- (c) `config-deploy` prints a warning naming it whenever it finds it. Upside: visible where it
  matters. Downside: a small new code path and test, for a one-time upgrade.
- Recommendation: (a), because the file is inert and the documented step is one move and one
  delete; an automatic deletion is the only option that could lose an owner's value.
