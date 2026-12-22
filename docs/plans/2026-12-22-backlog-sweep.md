# Backlog Sweep 2026-12-22 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development to implement this plan
> task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

Mode: quality

**Goal:** Close the open backlog items [80], [110], [49], [43], [46], [47], [48], [158] and [150] of soundtouch-watchdog
in one branch, each change test-first with a mutation proof for every new guard.

**Architecture:** Every change stays inside the existing layers (domain, application, adapters, composition; the three
import-linter contracts hold). The one new module is `adapters/logging/secret_filter.py`: a filter on
the logging handler replaces the configured secrets in every record before lib_log_rich sees it, so redaction lives in
the logging setup, never at a call site. The tidy items ([43], [46], [47], [48]) change code, tests, configuration validation and docs of the clock
repair. [158] bundles over-long parameter lists into records. [150] removes the template scripts and ships the repo as
its own Claude Code plugin with one skill.

**Tech Stack:** Python 3.15, pydantic, rich-click, lib_layered_config, lib_log_rich, pytest (xdist), ruff, pyright
strict, import-linter, bmk.

## Global Constraints

- Public repository (bitranox/soundtouch-watchdog): no private host names, IP addresses outside RFC 5737, room names,
  user paths or private project names in any committed text, commit messages included. Check every commit range with
  `pushcheck.py --range` (Task 13 runs it over the branch).
- Commit messages carry no AI attribution of any kind; write them to a file and commit with `git commit -F <file>`,
  never `-m`.
- Never change a file under `.github/` (template-managed, `default_cicd_public`).
- Every shell command that runs Python tools starts with `env -u VIRTUAL_ENV` (an exported `VIRTUAL_ENV` points `uv`
  and bmk at another checkout).
- `$TOOLBOX` is the `skills/compuse-toolbox/scripts` directory of the installed bitranox plugin (its plugin
  cache path on the machine that runs the plan).
- The repo gate is bmk's `make test`, run through the toolbox gate wrapper and judged by its `[FAIL]` or
  `All checks passed!` line, never through a pipe:
  `python3 $TOOLBOX/gate.py --gate "make test" --gate-cwd <worktree> --log <log file>`.
- Mutation proofs use
  `$TOOLBOX/mutation_arm.py`;
  each battery below names the arms; every arm must end KILLED (or KILLED BY ERROR) with a GREEN baseline first and
  last.
- Lint is solved, never exempted: no new `# noqa`, `# type: ignore`, `# pyright: ignore` or per-file-ignore. Task 10
  and Task 11 narrow `PLR0913` per-file-ignores; nothing widens one.
- Python floor and CI matrix: `requires-python` and the classifiers in `pyproject.toml` stay as they are (3.15 only;
  CI OS matrix from `[tool.ci].os`). No dependency floor changes in this plan.
- Docs describe the current code; no history narrative in docstrings, comments or user docs. ASCII punctuation only.
- Behaviour visible to an operator is listed in CHANGELOG `## [Unreleased]` (Task 13); the released sections stay
  untouched.

## How the tasks carry their code

Each task's complete change was built and gated in a scratch clone of `origin/main` at `0940629`, one commit per task,
and is stored as `docs/plans/2026-12-22-backlog-sweep/T<NN>.patch` (a `git diff` of that commit against the one
before). The patches are the code blocks of this plan: they hold every line, tests first in each file's hunk order.
A step "apply" means, from the worktree root:

```bash
git apply --index docs/plans/2026-12-22-backlog-sweep/T<NN>.patch
```

Apply them in task order; each applies cleanly onto the tree the earlier tasks left. Each task's battery spec sits
beside its patch as `T<NN>-battery.json` (labels, file anchors and the tests each arm must turn RED). Task 13 deletes
the patch directory once every task is in.

The RED step of a task applies the TEST half of its patch first: `git apply --index --include='tests/*'` (plus the
named non-test files a RED needs, where a task says so), runs the named tests and records the failure, then applies the
rest with `git apply --index --exclude='tests/*'`. Where a task's tests only pin behaviour a refactor must keep (Task 10,
Task 11) or have no RED by nature (a rename, a doc), the task says so and names the proof instead.

Test commands, run in the worktree (the venv there is synced with `env -u VIRTUAL_ENV uv sync --all-extras`):

```bash
env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q <tests>
```

A battery run, from the worktree root:

```bash
env -u VIRTUAL_ENV python3 $TOOLBOX/mutation_arm.py \
  --battery docs/plans/2026-12-22-backlog-sweep/T<NN>-battery.json --python .venv/bin/python --timeout 600
```

How the patches were proven before this plan was committed: a replay applied them in order onto a fresh clone of
`0940629` (each task's tests first, then the rest), and after every task the tree equalled that task's build commit;
ruff check, ruff format check, pyright and lint-imports passed at every task's state, and each RED and GREEN figure
quoted below is that replay's. Every battery ran against the finished build with every arm KILLED. With all thirteen
patches applied, `make test` (through the gate wrapper) passed: `{"result":"pass","stages":6,"scripts":15}`.

## Premises checked against `0940629`

Every finding id the items name was re-checked against the current code before planning. Closed without a task:

- [130] ALREADY-FIXED: `adapters/config/not_sensitive.py` lists `watchdog.intervals.pass_deadline_s`; `config` prints
  `pass_deadline_s = 300` and still redacts `smtp_password` (run in an isolated HOME); the tests are in
  `tests/test_config_display_not_sensitive.py`. lib_layered_config already offers the `NotSensitiveKeys` seam, so no
  library backlog line is needed.
- ALREADY-FIXED: m35 (one TOOL in `domain/digest.py`), m51 (`self_check.py` names `[watchdog.ssh] binary`), C M4, m49,
  the SpeakerBodyError half of C M7, C M9(b), B M1 and m18 (`watchdog.py` refuses an empty or control-character
  binary), B M10 (the lean module reference covers the modules at its grain), m5, FW-m5, the README half of B M9.
- NO-LONGER-APPLIES: A M5 (`RefusalReason.NO_TIME` is used by the wedge and account repairs), B M11 (every 0.4.x build
  reads `clock_repairs`; a rollback below 0.4.0 is not supported), C M11 (false premise: all three RFC 5737 nets are
  allowed in fixtures), m53 (no per-kind branch left), C M9(a) (one caller of `run_pass`), m32 and the dated-plan half
  of FW-m3 (dated plans are records, not living docs).
- Premises corrected: [110]'s line prints only when capture is off (`pytest -s`); [158]'s email helper lives in
  `adapters/cli/commands/email/_common.py` and its `site.py` hit is `FakeSpeaker.__init__`; five further over-long
  signatures implement published ports and keep their shape.

---

### Task 1: Remove the template scripts ([150], part 1)

**Files:**
- Delete: `rename.sh`, `rename_dry.sh`, `reset_git_history.sh`

**Skills:** none

**Interfaces:**
- Consumes: nothing.
- Produces: a root without the template scripts; Task 12 builds the skill and plugin.

**Out of scope** - do NOT touch, though they look related:
- `CHANGELOG.md` (the released entry naming the scripts is a record) and
  `docs/plans/2026-09-28-soundtouch-watchdog-m4.md` (the dated plan that ordered the removal).

**STOP conditions** - stop and report rather than improvise, if:
- `git grep -n -e rename.sh -e rename_dry.sh -e reset_git_history.sh -- . ':!CHANGELOG.md' ':!docs/plans/'`
  prints any line (something still runs them);
- the gate fails after the deletion.

- [ ] **Step 1: Prove nothing uses them**

Run: `git grep -n -e rename.sh -e rename_dry.sh -e reset_git_history.sh -- . ':!CHANGELOG.md' ':!docs/plans/'`
Expected: no output, exit 1.

- [ ] **Step 2: Delete them**

Run: `git apply --index docs/plans/2026-12-22-backlog-sweep/T01.patch` (removes the three files).

- [ ] **Step 3: Verify**

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_release_metadata.py`
Expected: PASS.

- [ ] **Step 4: Commit** (message file, for example "chore: remove the template's rename and history-reset scripts").

```bash
git commit -F <message file>
```

---

### Task 2: The real-send tests skip unless recipients are configured ([80])

**Files:**
- Modify: `tests/test_mail.py` (the "Real SMTP Integration" section, near line 1483)

**Skills:** none

**Interfaces:**
- Consumes: `EmailConfig(smtphosts=..., from_address=..., recipients=...)`.
- Produces: `_real_send_not_configured(config: EmailConfig) -> str | None` in `tests/test_mail.py` (test-local).

**Out of scope** - do NOT touch, though they look related:
- `src/soundtouch_watchdog/adapters/email/config.py`: the shipped `50-mail.toml` leaving `recipients` empty is
  intended; the test is what was wrong.

**STOP conditions** - stop and report rather than improvise, if:
- the fixture `smtp_config_from_env` is not the only place the real-send tests decide to skip;
- the RED arm below does not turn the `no-recipient` case RED.

- [ ] **Step 1: Write the failing test and the helper together**

The guard is test code only, so the test and the helper land in one step; the RED is a mutation of the helper.
Apply: `git apply --index docs/plans/2026-12-22-backlog-sweep/T02.patch`. It adds `_real_send_not_configured`, the
parametrized `test_the_real_send_tests_skip_unless_host_sender_and_recipients_are_all_configured` (ids `complete`,
`no-host`, `no-sender`, `no-recipient`) and makes the fixture skip with the helper's reason.

- [ ] **Step 2: Run it**

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_mail.py -k real_send_tests_skip`
Expected: `4 passed`.

- [ ] **Step 3: Prove the guard** (battery `T02-battery.json`: arm `80-recipients-dropped` removes
  `or not config.recipients`; a test-file mutation, the helper being test code)

Expected: `KILLED ... [no-recipient]`.

- [ ] **Step 4: Commit** ("test(mail): skip the real-send tests when no recipient is configured").

---

### Task 3: The failing-pass console line is captured and checked ([110])

**Files:**
- Modify: `tests/test_serve_loop.py`
  (`test_the_failing_pass_error_reaches_the_structured_log_without_the_token`, near line 2344)

**Skills:** none

**Interfaces:**
- Consumes: pytest's `capfd`; `lib_log_rich.runtime.flush()`.
- Produces: nothing for later tasks.

**Out of scope** - do NOT touch, though they look related:
- `src/soundtouch_watchdog/application/serve.py`: the line is the shipped console handler doing its job; only the test
  let it reach the terminal.

**STOP conditions** - stop and report rather than improvise, if:
- Step 1 does not count 1 line before the change (the premise moved).

- [ ] **Step 1: RED, measured** (`<scratch>` is the implementer's own `mktemp -d` directory)

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -s -q tests/test_serve_loop.py > <scratch>/t3-before.log 2>&1; grep -c 'ERRO' <scratch>/t3-before.log`
Expected: `1` (the stray `[ERRO]: station pass failed (1 in a row)` line).

- [ ] **Step 2: Apply** `git apply --index docs/plans/2026-12-22-backlog-sweep/T03.patch`: the test takes `capfd`,
  flushes the runtime and asserts the console copy holds the failing-pass line and the scrubbed URL, never the token.

- [ ] **Step 3: GREEN**

Run: the Step 1 command again, writing `<scratch>/t3-after.log`.
Expected: pytest passes (`129 passed`), `grep -c` prints `0`.

- [ ] **Step 4: Commit** ("test(serve): hold the failing-pass console line to the token rule").

---

### Task 4: A configured secret is masked everywhere in a log record ([49])

**Files:**
- Create: `src/soundtouch_watchdog/adapters/logging/secret_filter.py`
- Modify: `src/soundtouch_watchdog/adapters/logging/setup.py` (`init_logging`)
- Modify: `src/soundtouch_watchdog/adapters/logging/__init__.py` (module list)
- Modify: `src/soundtouch_watchdog/domain/text.py` (`scrubbed_traceback` docstring only: names where secrets are masked)
- Test: `tests/test_logging_secret_filter.py` (new)

**Skills:** bitranox:coding-python-logging, bitranox:coding-input-sanitization

This task has no patch: the plan review refused the first draft (scrub patterns on the traceback fields), so it is
built test-first from this text. Why a filter and not a scrub pattern: lib_log_rich's scrubber masks `extra` fields
only, never the message text, so `serve`'s "site pass failed (1 in a row): RuntimeError: ..." kept the secret beside a
masked traceback; it truncates a field (512 characters as shipped) before it scrubs, so a secret across the cut kept its
start; and it masks the whole field, which hides the diagnosis.

**Interfaces:**
- Consumes: `lib_layered_config.Config.get(dotted_path, default=None)`; the `StdlibLoggingHandler` that
  `lib_log_rich.runtime.attach_std_logging()` returns.
- Produces (adapter-private to `adapters/logging`):
  - `SECRET_SETTINGS: Final = ("email.smtp_password", "watchdog.admin.password", "watchdog.heartbeat.secret_url",
    "watchdog.ntfy.token")`
  - `secret_forms(config: Config) -> tuple[str, ...]`: every text to replace, longest first, without duplicates.
  - `SecretFilter(logging.Filter)`: built from those forms; `filter(record)` always keeps the record.

**Behaviour required:**
1. `init_logging` adds one `SecretFilter` to the handler `attach_std_logging()` returned, when at least one secret is
   configured. It runs before lib_log_rich truncates or scrubs anything.
2. The filter replaces each form by `***` in the rendered message (`record.getMessage()`, after which `args` is empty)
   and, recursively, in every string of the record's extra fields (mappings, lists, tuples, sets, keys included). Only
   the secret goes; the text around it stays readable. A record that quotes no secret is passed on unchanged, with its
   original `msg`, `args` and field objects.
3. Forms per secret: as configured; stripped of surrounding whitespace, as the settings models strip it; the body of
   its `repr`; the body of the `repr` of its UTF-8 bytes; percent-encoded (`urllib.parse.quote` with `safe=""`). For the
   heartbeat URL also its path with query, since an error can quote the path alone. An int value is read as its text.
4. A blank value, and any form shorter than 4 characters, is not replaced: replacing "a" would destroy every line. The
   module docstring says so, and names the other limit: a password given only as `send-email --smtp-password` is not in
   the configuration.
5. The filter never raises and never drops a record: a record whose message does not render is passed on unchanged and
   fails where it would have failed without the filter.
6. `exc_info` text is rendered by lib_log_rich itself; this project logs none (the existing rule: a traceback goes in a
   field). A test pins that `src` passes no `exc_info` and calls no `logger.exception`.

**Out of scope** - do NOT touch, though they look related:
- `[lib_log_rich] scrub_patterns` and `LOG_SCRUB_PATTERNS`: the operator's own patterns keep working beside the filter.
- the call sites that log exceptions; text a command prints to the operator's terminal.

**STOP conditions** - stop and report rather than improvise, if:
- a record can reach a sink without passing the handler `attach_std_logging()` returned (grep `src` for
  `lib_log_rich.runtime.bind` and `getLogger(`; a direct lib_log_rich logger would bypass the filter);
- a settings model has a `SecretStr` field `SECRET_SETTINGS` does not list.

- [ ] **Step 1: RED** - write the tests through the real `init_logging` with the SHIPPED payload limits, reading what a
  sink receives (the ring buffer dump): the message, `error`, `pass_error` and a traceback field of one failing-pass
  record; a secret lying across character 512 of a field; each form of point 3; a secret nested in a mapping and in a
  list; blank and 3-character secrets left alone; an operator's `LOG_SCRUB_PATTERNS` for a traceback field still in
  force beside the filter; a record without a secret unchanged; a message whose arguments do not render; the model-walk
  test for `SecretStr` fields; the `exc_info` rule.

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_logging_secret_filter.py`
Expected: the masking tests FAIL with the secret in the dump (an import stub for the new module is allowed); the
controls pass.

- [ ] **Step 2: GREEN** - write the module and the wiring. Run the same file plus `tests/test_logging.py`,
  `tests/test_email_traceback_logging.py`, `tests/test_serve_loop.py`, `tests/test_logging_dotenv_isolation.py` and
  `src/soundtouch_watchdog/adapters/logging`. Expected: all pass.

- [ ] **Step 3: Mutation proof** with `mutation_arm.py`, one arm each: the wiring removed, the message left unmasked,
  the extras left unmasked, the nested walk stopped at the first level, each form of point 3 dropped, one setting
  dropped, the length floor removed. Expected: every arm KILLED.

- [ ] **Step 4: Static checks** - `ruff check src tests`, `ruff format --check src tests`, `pyright`, `lint-imports`.

- [ ] **Step 5: Commit** ("fix(logging): mask a configured secret anywhere in a log record").

---

### Task 5: Repair configuration validation ([47])

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py` (`SshSettings._program_name`, new
  `_repairs_accounts`, `RepairSettings._repairable_only`, the `speaker_service_url` validator, `_repair_problems`, new
  `_one_dry_read_problem`)
- Modify: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/66-watchdog-repair.toml`,
  `.../68-watchdog-reachability.toml` (comments)
- Modify: `CONFIG.md`
- Test: `tests/test_repair_settings.py`, `tests/test_clock_repair_pass.py`, `tests/test_first_contact.py`

**Skills:** none

**Interfaces:**
- Consumes: `FindingKind.ACCOUNT_SHORT`, `ValidationInfo.data`.
- Produces: `_repairs_accounts(*, enabled: bool, kinds: tuple[FindingKind, ...]) -> bool` (module-private; the one
  statement of the account-short rule, used by `RepairSettings.repairs_accounts` and the URL validator).

Findings closed: m52 (a relative `[watchdog.ssh] binary` is refused), B M5/m10 (the `speaker_service_url` lookup runs
only when the account repair is on), m8 (`_repairs_accounts`), m9 (`enabled = true` with empty `kinds` is refused),
FW-m1 (a dry-run clock repair needs `repair_budget_s` above one clock read).

**Out of scope** - do NOT touch, though they look related:
- the second "speaker_service_url is required" error an empty enabled `kinds` also raises: the URL validator reads a
  refused `kinds` as account-short on purpose (the stricter reading); recorded as an open nit, not changed here.

**STOP conditions** - stop and report rather than improvise, if:
- a shipped default (`defaultconfig.d/`) or an example config sets a relative `binary` or `enabled = true` with empty
  `kinds` (the new refusals would break it);
- any test outside the three named test files goes red.

- [ ] **Step 1: RED** - `git apply --index --include='tests/*' docs/plans/2026-12-22-backlog-sweep/T05.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_repair_settings.py -k 'relative_path or leftover or resolves_the_speaker_service_url_again or no_kind or outlast_one_clock_read'`
Expected: `8 failed, 2 passed` (the two passing are controls); each failure names its missing refusal (no
`ValidationError` raised, or the leftover URL resolved). GREEN of the same selection: `10 passed`.

- [ ] **Step 2: GREEN** - `git apply --index --exclude='tests/*' docs/plans/2026-12-22-backlog-sweep/T05.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q -n 4 tests/test_repair_settings.py tests/test_first_contact.py tests/test_clock_repair_pass.py src/soundtouch_watchdog/adapters/config/watchdog.py`
Expected: all pass (`453 passed`).

- [ ] **Step 3: Mutation proof** - battery `T05-battery.json`, seven arms (`m52-relative-guard`,
  `m9-empty-kinds-guard`, `BM5-lookup-gate`, `FWm1-guard-off`, `FWm1-boundary`, `FWm1-not-called`, `m8-helper`).
Expected: 7 of 7 KILLED.

- [ ] **Step 4: Commit** ("fix(config): refuse a relative ssh binary, an empty repair kind list and a dry-run budget
  below one read").

---

### Task 6: Clock repair step ([43], code part 1)

**Files:**
- Modify: `src/soundtouch_watchdog/domain/clock_repair.py` (`kept_records`, the kind guard, the future-dated wording)
- Modify: `src/soundtouch_watchdog/application/clock_repair.py` (`_log_refusal`, sources asked before the write-ahead
  record, `_told`/`_Told` for detail, fix and said)
- Modify: `src/soundtouch_watchdog/application/watch_pass.py` (records of departed speakers are pruned each pass)
- Modify: `src/soundtouch_watchdog/application/ports.py` (`ClockSetter` docstring)
- Test: `tests/test_clock_repair_plan.py`, `tests/test_clock_repair_pass.py`

**Skills:** none

**Interfaces:**
- Consumes: `ClockRepairRecord`, `starts_window`, `ClockSetter.sources()`.
- Produces: `kept_records(records: Mapping[str, ClockRepairRecord], *, known: Collection[str], now: int,
  window_s: int) -> dict[str, ClockRepairRecord]` in `domain/clock_repair.py` (known speakers keep every record; a
  departed speaker's record stays while a report is owed or its window runs).

Findings closed: A M3 (sources before the write-ahead record; no source, no record), A M6 (planner refusals are
logged, switched-off ones are not), A M7c (`kept_records`), m1 (a finding of another kind is never planned), m6 (a
future-dated record says so), m46 (detail, fix and said built once), m47 (marker naming). Recorded instead of built:
m28 (the classifier runs with repair off; pure, its result discarded, the mutant equivalent): accepted.

**Out of scope** - do NOT touch, though they look related:
- `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py`: the setter's own changes are Task 7.

**STOP conditions** - stop and report rather than improvise, if:
- a speaker in `site.speakers` can lose its record through `kept_records` (the known set must win);
- the RED count differs from Step 1's expectation by more than the tests the patch adds.

- [ ] **Step 1: RED** - apply the tests and stub the new function so the module imports:
  `git apply --index --include='tests/*' docs/plans/2026-12-22-backlog-sweep/T06.patch`, then add to
  `src/soundtouch_watchdog/domain/clock_repair.py` a temporary `def kept_records(records, *, known, now, window_s):
  return dict(records)` (removed by Step 2's apply, which brings the real one; delete the stub first).

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_clock_repair_plan.py tests/test_clock_repair_pass.py`
Expected: `9 failed` (departed-record pruning, the kind guard, the future wording, the refusal log lines, no record
without a source).

- [ ] **Step 2: GREEN** - remove the stub, then
  `git apply --index --exclude='tests/*' docs/plans/2026-12-22-backlog-sweep/T06.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q -n 4 tests/test_clock_repair_pass.py tests/test_clock_repair_plan.py tests/test_watch_pass.py tests/test_serve_loop.py src/soundtouch_watchdog/application src/soundtouch_watchdog/domain/clock_repair.py`
Expected: all pass.

- [ ] **Step 3: Mutation proof** - batteries `T06-battery.json` (11 arms: `m1 kind guard`, `m6 future wording`,
  `M7c known`, `M7c owed`, `M7c window`, `M7c starts_window`, `M7c wiring`, `A M3 empty sources`,
  `A M6 switched-off skip`, `A M6 plan log`, `A M6 precondition log`) and `T06b-battery.json` (3 arms:
  `m46 helper fix`, `m46 helper said`, `m47 marker`).
Expected: 14 of 14 KILLED.

- [ ] **Step 4: Commit** ("fix(clock-repair): log refusals, prune departed records, ask for sources before the
  record").

---

### Task 7: Clock repair adapters and report ([43], code part 2)

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/process.py` (`SETTINGS_ENV_PREFIX`; `child_environment` always drops it)
- Modify: `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py` (sources de-duplicated without regard to case)
- Modify: `src/soundtouch_watchdog/adapters/speaker/ssh.py` (host-key-changed names)
- Modify: `src/soundtouch_watchdog/adapters/state/document.py` (no second sort), `application/state.py` (docstring)
- Modify: `src/soundtouch_watchdog/domain/clock_report.py` (`_FIX_LIMIT`, "the same as the watchdog's time", the next
  attempt rounded up to the minute)
- Test: `tests/test_clock_report.py`, `tests/test_process_bounded.py`, `tests/test_ssh_clock.py`,
  `tests/test_state_store.py`

**Skills:** none

**Interfaces:**
- Consumes: `default_env_prefix(LAYEREDCONF_SLUG)`.
- Produces: `SETTINGS_ENV_PREFIX` in `adapters/process.py` `__all__`.

Findings closed: B M4 (no child process sees `SOUNDTOUCH_WATCHDOG___*`), m17, m22, m36, m37, m48. Behaviour visible
to an operator: the next-attempt minute and the zero-offset wording (both in Task 13's CHANGELOG entry).

**Out of scope** - do NOT touch, though they look related:
- `src/soundtouch_watchdog/adapters/speaker/ssh.py`'s `PubkeyAcceptedAlgorithms` option (B M2): dropping it needs a
  live speaker check; re-filed.

**STOP conditions** - stop and report rather than improvise, if:
- a command the watchdog starts is found to read a `SOUNDTOUCH_WATCHDOG___` variable (grep the wrappers the docs name).

- [ ] **Step 1: RED** - `git apply --index --include='tests/*' docs/plans/2026-12-22-backlog-sweep/T07.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_ssh_clock.py tests/test_process_bounded.py tests/test_state_store.py tests/test_clock_report.py`
Expected: two collection errors (`tests/test_ssh_clock.py` and `tests/test_process_bounded.py` import
`SETTINGS_ENV_PREFIX`, which does not exist yet). For the assertion-level RED run
`tests/test_state_store.py tests/test_clock_report.py` alone: `5 failed, 189 passed` (the second sort, the
zero-offset wording, the 20:26 minute, the clipped fix and its control characters).

- [ ] **Step 2: GREEN** - `git apply --index --exclude='tests/*' docs/plans/2026-12-22-backlog-sweep/T07.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q -n 4 tests/test_clock_report.py tests/test_process_bounded.py tests/test_ssh_clock.py tests/test_state_store.py tests/test_mail_text_golden.py src/soundtouch_watchdog/adapters/process.py src/soundtouch_watchdog/domain/clock_report.py`
Expected: all pass (`304 passed`).

- [ ] **Step 3: Mutation proof** - battery `T07-battery.json`, 11 arms (`B M4 drop`, `m17 casefold`,
  `m17 first spelling`, `m22 single sort`, `m22 floors sort`, `m22 start floors sort`, `m36 zero`, `m37 ceil`,
  `m37 ceil overshoot`, `m48 bound`, `m48 control chars`).
Expected: 11 of 11 KILLED.

- [ ] **Step 4: Commit** ("fix(clock-repair): keep the watchdog's settings from child commands; report fixes").

---

### Task 8: Clock repair test tidy ([46])

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/memory/serve.py` (`SimulatedKill` moved here from the serve-loop test),
  `src/soundtouch_watchdog/adapters/memory/clock.py` (`RecordingClockSetter` gains `tick` and `on_sources` hooks,
  replacing the test-local `TimedClockSetter`)
- Modify: `tests/test_clock_repair_pass.py`, `tests/test_clock_repair_plan.py`, `tests/test_ssh_clock.py`,
  `tests/test_state_store.py`, `tests/test_cli_self_check.py`, `tests/test_routing.py`, `tests/test_serve_loop.py`,
  `tests/test_account_repair_pass.py`, `tests/test_account_repair_serve.py`, `tests/test_cli_repair.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 6's `kept_records` behaviour (the departed-record tests).
- Produces: `SimulatedKill` in `adapters/memory/serve.py`; `RecordingClockSetter(..., tick=..., on_sources=...)` in
  `adapters/memory/clock.py`.

Findings closed: C M6, C M7 (the deadline half), C M8 (part), m27, m30, C M10 (`_finding` renamed
`_with_programs`), C M12/m50, m2, m3, m16, m19, m21, m23, m29, m34, m40, m43. Three one-test scripting setters stay in
the test file (the repo keeps a single-use fake beside its test).

**Out of scope** - do NOT touch, though they look related:
- the production `ClockSetter` implementations: this task changes tests and in-memory fakes only.

**STOP conditions** - stop and report rather than improvise, if:
- any arm of the battery below SURVIVES (a test this task adds cannot tell the mutant apart).

- [ ] **Step 1: RED by mutation** - the code under test is already correct, so the RED of each new test is the mutant
  the old suite let through. Measured on `0940629` with the old tests: `V-m16-end-dropped` and
  `V-m19-no-whitespace-collapse` survive them, and each other arm in Step 3 names a path its finding showed untested
  (a surviving mutant or a test that stopped short). Renames and moves have no RED; their proof is the suite staying
  green.

- [ ] **Step 2: Apply** `git apply --index docs/plans/2026-12-22-backlog-sweep/T08.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q -n 4 tests src`
Expected: all pass.

- [ ] **Step 3: Mutation proof** - battery `T08-battery.json`, 11 arms (`V-CM7-read_clock-deadline`,
  `V-m29-attempts-and`, `V-CM6-dryrun-no-window`, `V-CM6m40-interrupted-no-window`,
  `V-m40-interrupted-never-marked`, `V-CM12-selfcheck-ignores-enabled`, `V-m21-reported-lax-bool`,
  `V-m34-recovered-note-rule-dropped`, `V-m43-lead-two-longer`, `V-m19-no-whitespace-collapse`, `V-m16-end-dropped`).
Expected: 11 of 11 KILLED (m29's arm by error).

- [ ] **Step 4: Commit** ("test(clock-repair): close the mutants the clock repair tests let through").

---

### Task 9: Clock repair docs and report wording ([48])

**Files:**
- Modify: `CONFIG.md`, `INSTALL.md`, `src/soundtouch_watchdog/adapters/config/defaultconfig.d/66-watchdog-repair.toml`
  (comments only; edit TOML with the Edit tool)
- Modify: `src/soundtouch_watchdog/domain/clock_report.py` (a held clock's next attempt: "only if the clock is reset
  again, not before ..."), `src/soundtouch_watchdog/domain/findings.py` (the `clock-reset` fix text names every switch)
- Modify (docstrings): `application/clock_repair.py`, `application/ports.py`, `application/serve.py`,
  `application/watch_pass.py`, `domain/repair.py`
- Test: `tests/test_clock_report.py`, `tests/test_mail_text_golden.py`

**Skills:** bitranox:docs-write-architecture

**Interfaces:**
- Consumes: Task 7's rounded `not before` minute (the two edits meet in `_next_attempt`).
- Produces: nothing new.

Findings closed: A M2 (rest)/m25, A M7a, A M7b, B M6, B M7, B M8, B M9 (CONFIG half), m4, m11, m14, m42, FW-m3
(`serve.py`), FW-m4.

**Out of scope** - do NOT touch, though they look related:
- `docs/systemdesign/module_reference.md` (owned by its lean rewrite; B M10 is closed),
  `docs/plans/*.md` dated plans (records).

**STOP conditions** - stop and report rather than improvise, if:
- a golden mail line changes beyond the three held "Next attempt" lines and the two clock-reset "Fix" lines.

- [ ] **Step 1: RED** - `git apply --index --include='tests/*' docs/plans/2026-12-22-backlog-sweep/T09.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_clock_report.py tests/test_mail_text_golden.py`
Expected: `6 failed, 53 passed`, at assertion level: `'    Next attempt: not before 2026-09-27 20:26 UTC' !=
'    Next attempt: only if the clock is reset again, not before 2026-09-27 20:26 UTC'`, plus the golden mismatches.

- [ ] **Step 2: GREEN** - `git apply --index --exclude='tests/*' docs/plans/2026-12-22-backlog-sweep/T09.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_clock_report.py tests/test_mail_text_golden.py`
Expected: `59 passed`.

- [ ] **Step 3: Mutation proof** - battery `T09-battery.json` (`AM7a-held-branch-off`, `AM7a-held-for-all`).
Expected: 2 of 2 KILLED.

- [ ] **Step 4: Commit** ("docs(clock-repair): say what a held clock's next attempt waits for; tidy the repair
  docs").

---

### Task 10: Bundle the CLI adapters' long parameter lists ([158], part A)

**Files:**
- Modify: `pyproject.toml` (`[tool.ruff.lint.per-file-ignores]`: `PLR0913` narrowed; edit with tomlkit or the Edit
  tool, never sed)
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/{accept,alert_trial,config,install_service,mail_preview,
  release_speaker,repair,repair_reset,self_check,serve}.py`, `.../email/{_common,send_email,send_notification}.py`,
  `src/soundtouch_watchdog/adapters/cli/{context,root,state_file,watchdog_settings}.py`
- Test: `tests/test_cli_email.py`, `tests/test_mail.py`, `tests/test_permission_defaults.py`,
  `tests/test_repair_reset.py`

**Skills:** bitranox:coding-python-refactoring

**Interfaces:**
- Produces: `_DeployOptions` (config deploy options record); `store_cli_context(ctx: click.Context, state:
  CLIContext) -> None`; `StateCommand` (the state-file command's name, words, envelope and logger); `SettingsChecks`
  and `SITE_CHECKS` (which settings checks a command runs). The click options of `send-email` and
  `send-notification` build `EmailConfigOverrides` directly (dest renames plus `_hosts_or_none` and `_secret_or_none`
  callbacks); `_check_options` splits into `_refuse_root_overrides` and `_refuse_wait_without_start`.

No flag, message, exit code or envelope changes: the existing CLI tests pin the behaviour and must stay green.

**Out of scope** - do NOT touch, though they look related:
- the five over-long signatures that implement published ports (`SendEmail`, `SendNotification`,
  `DeployConfiguration` and their in-memory twins): their shape is the port's contract; their files keep `PLR0913` in
  the per-file-ignores.

**STOP conditions** - stop and report rather than improvise, if:
- `env -u VIRTUAL_ENV .venv/bin/ruff check --isolated --select PLR0913 src` reports a function outside the files the
  narrowed ignores name;
- any existing CLI test changes its expected output.

- [ ] **Step 1: Pin the existing behaviour** - before the refactor the existing CLI tests are green; they must stay
  green unchanged. The new tests name the records this task introduces, so they collect only with the code (a
  test-only apply gives two collection errors).

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q -n 4 tests/test_cli_accept.py tests/test_cli_repair.py tests/test_cli_self_check.py tests/test_repair_reset.py tests/test_cli_email.py tests/test_permission_defaults.py`
Expected: PASS.

- [ ] **Step 2: Refactor** - `git apply --index docs/plans/2026-12-22-backlog-sweep/T10.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q -n 4 tests src && env -u VIRTUAL_ENV .venv/bin/ruff check . && env -u VIRTUAL_ENV .venv/bin/pyright`
Expected: all pass, `All checks passed!`, `0 errors`.

- [ ] **Step 3: Mutation proof** - battery `T10-battery.json`, 13 arms (each option reaching its own field, the state
  command's name, words, envelope, log and traceback, the settings checks refused and reported).
Expected: 13 of 13 KILLED. A mutant dropping the `--smtp-password` callback is equivalent (an empty value is refused
the same way further on) and is not in the battery.

- [ ] **Step 4: Commit** ("refactor(cli): bundle long parameter lists into records; narrow PLR0913 ignores").

---

### Task 11: Bundle the in-memory adapters' long parameter lists ([158], part B)

**Files:**
- Modify: `pyproject.toml` (per-file-ignores), `src/soundtouch_watchdog/adapters/memory/{__init__,install,site,
  wifi}.py`
- Test: `tests/test_cli_install_service.py`

**Skills:** bitranox:coding-python-refactoring

**Interfaces:**
- Produces: `InstallDoubles` (the install-service doubles bundled); `FakeSpeaker` and `ScriptedProber` as dataclasses.

**Out of scope** - do NOT touch, though they look related:
- `adapters/memory/email.py` and `adapters/memory/config.py`: in-memory twins of published ports (Task 10's rule).

**STOP conditions** - stop and report rather than improvise, if:
- after this task `pyproject.toml`'s `PLR0913` entries name anything besides the four click callback files,
  `application/ports.py`, `adapters/config/deploy.py`, `adapters/email/transport.py`, `adapters/memory/config.py` and
  `adapters/memory/email.py` (plus `tests/*.py`, which this plan leaves alone).

- [ ] **Step 1: Apply** `git apply --index docs/plans/2026-12-22-backlog-sweep/T11.patch` (tests and code: a pure
  refactor whose proof is the unchanged suite plus the arms below).

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q -n 4 tests src && env -u VIRTUAL_ENV .venv/bin/ruff check . && env -u VIRTUAL_ENV .venv/bin/pyright`
Expected: all pass.

- [ ] **Step 2: Mutation proof** - battery `T11-battery.json`, 3 arms (`install-clock-swapped`,
  `install-homes-ignored`, `prober-steps-from-durations`).
Expected: 3 of 3 KILLED.

- [ ] **Step 3: Commit** ("refactor(memory): bundle the in-memory doubles' parameters").

---

### Task 12: The repo is its own Claude Code plugin with one skill ([150], part 2)

**Files:**
- Create: `.claude-plugin/plugin.json` (name `soundtouch-watchdog`, version equal to `[project].version`, MIT,
  homepage and repository `https://github.com/bitranox/soundtouch-watchdog`)
- Create: `.claude-plugin/marketplace.json` (one plugin, `"source": "."`)
- Create: `skills/soundtouch-watchdog/SKILL.md`
- Test: `tests/test_release_metadata.py`

**Skills:** bitranox:meta-skill-writer

**Interfaces:**
- Consumes: the CLI's commands as `soundtouch-watchdog --help` lists them (accept, check, config, config-deploy,
  config-generate-examples, info, install-service, mail-preview, release-speaker, repair, repair-reset, self-check,
  send-email, send-notification, serve, test-alert).
- Produces: plugin metadata `make bump-patch` keeps in step (bmk syncs `plugin.json` upward).

This is the M4 plan's Task 6 (baseline RED) and Task 7 (skill and plugin GREEN), adapted to the current CLI. The
baseline was run with a text-only probe on the cheap tier: 4 of 7 operator questions answered wrong without the skill,
7 of 7 right with it (answers kept in the drafter's scratch notes, not committed).

**Out of scope** - do NOT touch, though they look related:
- the central marketplace mirror (M4 Task 14), the public listing (M4 Task 15) and branch protection: other repos or
  repo settings; re-filed.

**STOP conditions** - stop and report rather than improvise, if:
- `claude plugin validate --strict .` in a fresh clone of the branch fails.

- [ ] **Step 1: RED** - `git apply --index --include='tests/*' docs/plans/2026-12-22-backlog-sweep/T12.patch`

Run: `env -u VIRTUAL_ENV .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_release_metadata.py`
Expected: `5 failed, 52 passed` (plugin.json is missing; version, marketplace, repository and skill front matter).

- [ ] **Step 2: GREEN** - `git apply --index --exclude='tests/*' docs/plans/2026-12-22-backlog-sweep/T12.patch`

Run: the Step 1 command. Expected: `57 passed`.

- [ ] **Step 3: Mutation proof** - battery `T12-battery.json`, 7 arms (`plugin version drifts`,
  `marketplace source not .`, `plugin licence not MIT`, `plugin repository elsewhere`,
  `skill install line names another plugin`, `skill description not Use when`, `marketplace names a second plugin`).
Expected: 7 of 7 KILLED.

- [ ] **Step 4: Validate** in a fresh clone: `git clone --no-local <worktree> <scratch>/v && cd <scratch>/v && claude
  plugin validate --strict .` Expected: exit 0.

- [ ] **Step 5: Commit** ("feat: ship the soundtouch-watchdog skill as this repo's Claude Code plugin").

---

### Task 13: CHANGELOG, patch directory removal and the full gate

**Files:**
- Modify: `CHANGELOG.md` (`## [Unreleased]` only)
- Delete: `docs/plans/2026-12-22-backlog-sweep/` (the patches and battery specs)

**Skills:** none

**Interfaces:**
- Consumes: every earlier task.
- Produces: the branch ready for the merge and the 0.4.4 release.

**Out of scope** - do NOT touch, though they look related:
- the released sections of `CHANGELOG.md`; the version (the release step bumps it).

**STOP conditions** - stop and report rather than improvise, if:
- the gate fails, or `pushcheck.py --range origin/main..HEAD --visibility public` is not `SAFE TO PUSH`.

- [ ] **Step 1: Write the entry** - `git apply --index docs/plans/2026-12-22-backlog-sweep/T13.patch` adds the
  `### Added`, `### Fixed`, `### Changed` and `### Removed` blocks under `## [Unreleased]`. Check each sentence against
  the finished build: run `soundtouch-watchdog --help` and one `config` with a relative `binary` in an isolated HOME,
  and quote what they print where the entry names a message.

- [ ] **Step 2: Remove the patch directory**

```bash
git rm -r -q docs/plans/2026-12-22-backlog-sweep
```

- [ ] **Step 3: Full gate**

Run the gate wrapper from Global Constraints with `--gate-cwd` the worktree. Expected: `All checks passed!`, rc 0.

- [ ] **Step 4: Public-text check**

Run: `python3 $TOOLBOX/pushcheck.py --range origin/main..HEAD --visibility public`
Expected: `SAFE TO PUSH`.

- [ ] **Step 5: Commit** ("docs(changelog): unreleased entries for the backlog sweep").

---

## Re-filed (not in this plan)

Each needs its own backlog line, worded as below:

- M4 Task 14: mirror the `soundtouch-watchdog` skill into the central bitranox-skills marketplace (another repo).
- M4 Task 15: list the plugin in a public catalogue (third party).
- Branch protection for `main` (the repo now ships a skill, so the marketplace rule applies: no force-push, no
  deletion, enforce admins): a repo setting outside this sweep's approval.
- The skill's GREEN on the top model tier (the baseline ran on the cheap tier only).
- README's commands table lacks five commands (`config-generate-examples`, `info`, `mail-preview`,
  `release-speaker`, `repair-reset`).
- The remedy text for a root-owned state file (the skill names it; the CLI's refusal could say it).
- B M2: drop `PubkeyAcceptedAlgorithms=+ssh-rsa` or state an OpenSSH floor; needs a live speaker check.
- FW-m2: an owed clock-repair report with the repair switched off is still routed by `carries`; the earlier owner
  decision rested on "with the repair off there are none", which is false (a leftover owed report exists). An owner
  question.
- m38: speaker-supplied ids reach about 16 log calls unfiltered; the root fix is one control-character filter at the
  log sink, larger than a tidy.
- m9's side effect: an enabled repair with empty `kinds` also gets a misleading "speaker_service_url is required"
  error (Task 5's out-of-scope note).
- README has no plugin install line (`claude plugin validate --strict .` passes and advises one after Task 12).

The unticked box of the M3 plan's Task 1 Step 7 ([150]'s line names it) is closed without a change: dated plans are
records of their run, not living documents.

Accepted with reason: m28 (the classifier runs with repair off; it is pure and its result discarded, so the mutant is
equivalent). Decided: B M11 (no rollback below 0.4.0 is supported; nothing to build).
