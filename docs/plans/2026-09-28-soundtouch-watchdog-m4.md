# soundtouch-watchdog M4 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development (recommended) or bitranox:process-plan-executor to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Version 1.0.0 in public: the skill (written baseline first), the docs rewritten for this
project with every licence claim checked, the repo as its own Claude Code plugin marketplace plus a
mirror in the central `bitranox-skills` marketplace, a proof that no private data is in any tracked
file or in git history, then the public GitHub repo and the PyPI release, each outward step behind
an OWNER GATE.

**Architecture:** No new runtime code. M4 changes documentation, repository metadata, one tested
release tool (`scripts/private_data_scan.py` with its own patterns in `scripts/private_patterns.py`),
the notebook, and the skill directory. Order follows C1 decision 1: version 1 = M2 (alerting,
read-only) + M4, released BEFORE M3; M3 (repair) later ships as 1.1.0 through Tasks 9, 10, 13 and
14 of this plan.

**Tech Stack:** as M2, plus `bitranox:meta-skill-writer` (skill), `bitranox:write-humanize-en`
(public prose), `bitranox:docs-md-table-formatting`, bmk `make test` / `make test-all` /
`make release`, `gh` for the repo and its settings, the compuse toolbox `ci_wait` jig for CI.

## Global Constraints

Everything under "Global Constraints" in `docs/plans/2026-09-27-soundtouch-watchdog-implementation.md`
and in `docs/plans/2026-09-28-soundtouch-watchdog-m2.md` still binds, verbatim. M4 adds:

- **OWNER GATE means stop and ask.** Every outward-facing step (anything that creates, changes or
  publishes something outside this machine) is an OWNER GATE: the executor stops, shows the exact
  command(s) and the exact content going out, asks ONE decision with options, upsides, downsides
  and a recommendation, and waits. A previous yes never carries over to the next gate. The gates
  are OG-1 to OG-8 below; nothing outward happens anywhere else. The owner's private Gitea
  (`ssh://gitea/...`) is not outward: it is as private as this machine's disk, so a push there
  (the pre-rewrite backup of Task 9 Step 1, a private plans repo chosen at Q1a (d)) needs no
  owner gate and no scan; creating a repo there is still the owner's step in the Gitea web UI.
- **Every push is preceded by the private-data scan of the exact sha it pushes.** This binds the
  first push, every later push of this repo (a CI fix, a recorded answer, the 1.1.0 release of
  M3), and every push of the central mirror (there the scan covers every line the commit to be
  pushed adds, with `--diff`, and its liveness pair runs with the real terms file). Only pushes to
  the owner's private Gitea are exempt (above). The scan's liveness pair runs first, and at the gate `git rev-parse` of
  the ref to be pushed must equal the sha the scan signed off; if it does not, the scan runs
  again. After the first push, history is append-only: no force push, no squash, no rewrite (the
  repo is a marketplace).
- Private data lives only in git-ignored files. The scan's deny-list is itself private and lives
  in an untracked file; the scan report stays under `.bitranox/` (git-ignored).
- Docs describe the code as it is; no operational data (no site names, site or speaker counts,
  measured figures from the owner's sites, incident times, the owner's private file names,
  addresses), and no description of the owner's private monitoring or its incidents (a tracked
  file may say that a recorded incident spread one wrong write account-wide, and no more). Examples use 192.0.2.0/24, `F0F0...` ids, `Speaker n`.
- Public prose (README narrative, the skill, the GitHub description, a catalogue entry) goes through
  `bitranox:write-humanize-en`; ASCII punctuation only.
- `.github/` is template-managed: never edited here; a CI change goes into the
  `default_cicd_public` template and its `distribute.sh`.
- The default branch is `main`, protected right after the first push.
- The PyPI release waits for C2 to be clean (design: "PyPI through `make release` once the live
  week is clean").
- The plugin version equals the package version on every shipped change.

---

## Inputs, frozen

- Branch `watchdog-plans` from `watchdog-m2` at `155b144`. M2 Tasks 12-17 are being built; their
  outline rows are the commands and files the docs describe (`serve`, `accept`, `test-alert`,
  `self-check`, `install-service`, the compose example, the `[watchdog.*]` config sections).
- The design ("Install and the skill", "Release", "Testing" (the live bar), "Open questions": the
  ntfy public-topic warning and the template docs with their licence claims).
- The M1 plan's HIGH and MID M4 rows, and C1 decisions 1 (release after M2), 2 (heartbeat), 3
  (`install-service` as a command) and 4 (a host without ensurepip needs `uv tool install`), and
  the owner's C1 scope (the owner scoped C1 to the home site), all in `EXECUTION-USER-REVIEW.md` (git-ignored).
- `.bitranox/sdd/final-review-triage.md` (git-ignored), rows deferred to M4 or to "next touch",
  all folded into Tasks 2-5 below and listed in the triage map.
- `.bitranox/sdd/plans-review.md` (git-ignored): the adversarial review of the first draft of this
  plan and M3; every finding is taken in below or answered under "Review findings not taken, and
  why".
- Workspace conventions: a tool repo that ships a skill is its own single-plugin marketplace
  (`.claude-plugin/plugin.json` + `marketplace.json`, `skills/<name>/SKILL.md`), mirrored into
  `bitranox-skills` with three by-convention divergences (the `name:` field, its H1 echo, the
  repo-only self-install blockquote); the central catalogue names a tool-backed mirror with an
  area prefix (`infra-proxmox-bindsnap`, `infra-storage-check-zpools` in `MIRRORED_SKILLS`); a
  marketplace's default branch is protected (`allow_force_pushes: false`,
  `allow_deletions: false`, `enforce_admins: true`); PyPI publishes through the template's
  `default_release_public.yml` with a Trusted Publisher or a token, and the template's codecov
  upload step has `fail_ci_if_error: false`.
- Measured on this branch while writing this plan (2026-09-28): no git remote is configured; the
  PyPI name `soundtouch-watchdog` and the GitHub repo `bitranox/soundtouch-watchdog` are both
  free; `notebooks/Quickstart.ipynb` still runs `soundtouch_watchdog hello`, which M0
  removed, and installs from `git+https://github.com/bitranox/soundtouch_watchdog.git` (the
  underscore name, a repo that does not exist), and CI executes that notebook from the repo root
  without installing the checkout (the first public CI run would be red); `ai-transparency.md`
  claims the GNU AGPL v3 and describes another project, while `LICENSE`, `pyproject.toml` and the
  README badge say MIT; the README badges name `bitranox/soundtouch_watchdog` (underscore) and
  carry the template's codecov token and qlty id; `CHANGELOG.md` is the template's history up to
  1.7.2 while the package is 0.1.0; `docs/plans/*.local.md` is ignored only through
  `.git/info/exclude`, which a clone does not carry; `.bitranox/` is ignored only by an untracked
  `.bitranox/.gitignore` that ignores itself, so a clone does not ignore it either;
  `OPEN-WORK.md` and `handover.md` are tracked; one RFC 1918 address is in history (not in the
  tree at `155b144`): the conventional unrouted "blackhole" address an earlier version of the M2
  deadline test used as a silent peer (commit `62307b0` and handover notes), not private data;
  tests import `scripts/` modules by bare name (pytest `pythonpath = ["src", "scripts"]`); the
  `bitranox-skills` clone holds an untracked leftover directory
  `plugins/bitranox/skills/infra-soundtouch-decloud/` (scripts and tests, no SKILL.md), not part
  of any mirror.
- Tracked plans that carry what the scan cannot see (measured site figures, speaker and site
  counts, an incident time, the private guard's file names, per-site cadences, and descriptions
  of the owner's private monitoring, its rules and its incidents), at `1080854`:
  `docs/plans/2026-09-27-soundtouch-watchdog-implementation.md` lines 69-70, 100-101, 673, 1466,
  3998 and 4019-4020; `docs/plans/2026-09-28-soundtouch-watchdog-m2.md` lines 55-57, 113, 121,
  128, 134 and 138-143; `docs/plans/2026-09-27-soundtouch-watchdog-design.md` lines 8-11 (it
  names the private context file and the private monitoring code it generalises);
  `OPEN-WORK.md` line 14; the M3 plan as committed at `d403b27` (figures at lines 128, 185 and
  467; the private monitoring's rules, behaviour and incidents at lines 71-83, 103, 127-146,
  156, 164-167, 185, 406-407, 466-470 and 488) and as committed at `1080854` (the same kind at
  lines 92-106, 162-188, 199, 285, 355, 609, 676, 698 and 721) and as committed at `714f867`
  (the private monitoring's behaviour at lines 130-131, 141, 143-144, 409, 419-427, 652 and
  665); and one tracked file outside `docs/plans/`, `tests/fixtures/README.md` line 45 at
  `714f867` (it says what the private monitoring documents), which Task 1 Step 3 rewords in the
  tree whatever Q1a decides. The M3 lines are gone from the tree after the third fix round and
  stay in those three commits. These pointers are what Q1
  shows the owner, re-grepped at the time (and the tracked plans searched again for any further
  description of the private monitoring, since a list of line numbers rots); the lines themselves
  are never copied into a tracked file.

## Elephants in the room (checked before writing)

- **Scope for one builder.** Fifteen tasks, most of them docs and operations; the only code is the
  scan tool. The heavy one is the skill (baseline, write, baseline again with subagents). One
  builder; Tasks 1-8 can run during C2's week because none of them is outward.
- **Riskiest assumption 1: the first CI run is green.** CI has never run for this repo (no remote).
  Known reds before the first push: the notebook calls a removed command and installs from a repo
  that does not exist; M2 adds OS-specific code (flock versus `LockFileEx`, SIGTERM,
  `faulthandler`, POSIX file modes, a Linux-only `systemd-analyze` test, `tzset` only on POSIX)
  that has only run on Linux. Answered by Task 5 (notebook) and Task 8 (a Windows preflight on the
  Windows dev box and `make test-all`). macOS has no local box; CI is its first run, and a red
  there is fixed with a new commit (scanned before its push), never a rewrite.
- **Riskiest assumption 2: the private-data proof proves something.** A scan that shares the
  redaction tool's own patterns can only confirm the redactor ran. Answered by Task 2: the scan
  owns a WIDER oracle (structural patterns plus every literal value harvested from the raw
  captures and the private context, case-insensitive on word boundaries, base64 payloads decoded),
  a test that it finds everything the redactor replaces, and a liveness pair (a planted positive in
  a scratch clone must be found, by name, before a clean result counts).
- **Riskiest assumption 3: history can still be changed.** It can, for free, only until the first
  push. So the scan covers every blob, message, ref and identity in history, Q1 is asked at Task 1
  (early enough to act on before Task 9), and OG-1 is the last moment a rewrite is possible. After
  OG-3 it is never an option.
- **Riskiest assumption 4: the scan sees what matters.** It finds addresses, ids and deny-list
  literals; it cannot find a speaker count, an incident time or the shape of a private system in
  prose. The tracked plans carry such lines (Inputs). Answered by Q1 (the owner decides with the
  pointers in front of him, told plainly that untracking or editing does not remove history) and
  by Task 9 Step 4 (a by-eye review that has no "may keep" exception).
- **Riskiest assumption 5: the pushed sha is the scanned sha.** Work happens on an M4 branch while
  C2 can still require M2 fixes. Answered by Task 9 Step 0 (everything merged, `main`
  fast-forwarded, then scanned) and the Global Constraint that asserts the sha at every gate.
- **Adopt versus rebuild.** Adopt: the template's release workflow and `make release`; the
  sibling `soundtouch-decloud` layout for the plugin files; the lean `module_reference.md` of the
  CLI template; the existing fixture leak guard (it keeps working, now importing the scan's
  patterns). Rebuild: README, INSTALL, CONFIG, CHANGELOG, ai-transparency and the notebook,
  because the template's text describes another product and a rename cannot fix meaning.
- **Is the real problem solved?** The owner wants other AfterTouch owners to get the watchdog
  without asking: that needs PyPI (the compose example runs a pinned `uvx soundtouch-watchdog`),
  install docs that work on a host without ensurepip, and a skill that sets it up and explains an
  alert. All three are tasks here; the repo and PyPI are the gates.

## Decisions this plan takes (autonomous; logged in EXECUTION-USER-REVIEW.md)

1. **Order (C1 decision 1).** 1.0.0 = M2 + M4. The v1 docs and skill say plainly that repair is
   not in this version; M3 updates both for 1.1.0 and releases through Tasks 9, 10, 13 and 14.
2. **Tasks 1-8 may run during C2's week.** Task 9 waits until C2 is closed, every fix C2 required
   is merged, and `main` is fast-forwarded to the M4 branch, so the sha it scans is the sha OG-3
   pushes; OG-2 onward waits for C2 clean (design).
3. **Version 1.0.0**, and `CHANGELOG.md` restarts with one 1.0.0 entry: the template's history is
   the template's, not this project's, so it is removed rather than reworded (triage row 1).
4. **Template leftovers are removed**: `rename.sh`, `rename_dry.sh`, `reset_git_history.sh` (a
   history-rewrite script has no place in a marketplace that must never be force-pushed; the
   sibling CLI repos ship none of the three). The README badges point at
   `bitranox/soundtouch-watchdog`; the template's codecov token and qlty id are removed.
5. **Ignore rules move into the tracked `.gitignore`**: `docs/plans/*.local.md` (today only in
   `.git/info/exclude`), `*.local.json` (already), `*.local.txt`, `.bitranox/` (today only in a
   self-ignoring untracked file), `EXECUTION-USER-REVIEW.md` (already). A clone must be as safe as
   this checkout.
6. **The leak proof is a tested script, not a checklist** (`scripts/private_data_scan.py`): it reads
   its deny-list from an untracked `.bitranox/private-terms.local.txt` and matches each literal
   case-insensitively on word boundaries (room and speaker names are short common words; a bare
   substring match would drown in hits that then get allowlisted wholesale); it adds structural
   patterns (RFC 1918, MAC with and without separators, 12-hex ids outside the `F0F0` fixture
   shape, account and serial shapes); it decodes base64 and base64url tokens and scans the decoded
   text too; and it covers the tree at a sha, every blob in history, every commit and tag message,
   every ref name and every author and committer identity, or (for another repo's commit, such as
   the central mirror's) only the lines a commit range adds (`--diff`). A terms file that is
   missing, unreadable or holds no literal is exit 2: a scan with nothing to look for cannot say
   "clean". Allowlist entries carry a reason (the
   blackhole address an earlier deadline test used). It exits 0 clean, 1 hits, 2 could not tell,
   with `--json`; an exception of its own (an import, an unreadable file, a failing `git` call) is
   caught and exits 2, never 1, so "hits" always means hits.
7. **The scan owns its patterns** in `scripts/private_patterns.py`. The fixture leak guard
   (`tests/test_fixtures_redacted.py`, also a verifier) imports them by bare module name, as the
   tests already import `replay_guard_journal`. The redactor (`tests/fixtures/redact_captures.py`,
   the fixer) keeps its own patterns, and a test proves the scan finds every value the redactor
   replaces in a planted corpus, so the verifier is at least as wide as the fixer. That proof is
   only as wide as its corpus, so the ENUMERATION is pinned too: a test lists every compiled
   `re.Pattern` at module level in `redact_captures.py` and in `private_patterns.py` and fails on
   any pattern with no planted case (a mapping from pattern name to planted value), so a new rule
   in either file without a planted value turns the suite red.
8. **The skill ships no script**: it drives the CLI, so the central marketplace's
   "every shipped script has sibling tests" rule is not triggered, and nothing executable is
   mirrored. Its baselines run on `bitranox:baseline-probe` (no Read tool: the skill text is
   inlined in the prompt) and are checked for contamination twice: the toolbox
   `redcheck.py --corpus-cascade` for this machine's memory, and separately for the installed
   `soundtouch-decloud` plugin, which the probe's Skill tool can load from any directory.
9. **Plugin version = package version.** `make bump-*` rewrites `.claude-plugin/plugin.json` too;
   a test pins `plugin.json` version == `pyproject.toml` version == `__init__conf__.version`.
10. **PyPI through a Trusted Publisher** (a pending publisher set up before the first release), not
    a token: nothing secret to store or rotate. The token path stays available (template hybrid
    auth) if the owner prefers it (OG-5).
11. **A Windows preflight before the first push** on the Windows dev box (`.venv-win` on the
    shared mount, run directly, not `uv run`), because CI's first Windows run should not be where
    a flock or signal assumption is found.
12. **Branch protection right after the first push** (marketplace iron rule), as its own gate.
13. **History is not rewritten unless private data is in it.** A scan hit adjudicated as a real
    leak in history, or the owner's answer to Q1a, makes it private data; nothing else does.
    Commit `90d0e51`'s message holds one non-ASCII arrow; that breaks a style rule, not privacy,
    and rewording it needs a history rewrite: reported at OG-1 with the recommendation to leave
    it. (This decides the first draft's Q2; the owner is asked about history only through Q1a or a
    real leak.)
14. **1.0.0 is released after a clean C2 at the home site.**
    The design's live bar is "read-only for several days at one site next to its existing guard"
    and "PyPI ... once the live week is clean"; the owner scoped C1 to the home site. No
    firmware-20 speaker has been watched live by this code: README and CHANGELOG
    state that as a known limit (such a speaker is expected to show as `unregistered`, which is
    never alerted and never repaired), not as a gate. (This decides the first draft's Q3.)
15. **The central mirror is named `infra-soundtouch-watchdog`**, following the area-prefix
    precedent of the tool-backed mirrors (`infra-proxmox-bindsnap`,
    `infra-storage-check-zpools`). Whether `soundtouch-decloud` is mirrored too is outside this
    plan; the untracked `infra-soundtouch-decloud/` leftover in the clone is left alone and never
    swept into a commit (Task 14 commits by path). (This decides the first draft's Q4.)
16. **Codecov never blocks CI**: the template's upload step has `fail_ci_if_error: false`, and the
    template's codecov token and qlty id are removed (decision 4). What remains is Q5: whether this
    repo gets its own coverage and quality badges.
17. **The notebook installs the checkout, not GitHub.** Its bootstrap walks up from the working
    directory to the `pyproject.toml` that names `soundtouch-watchdog` and installs that
    directory non-editable (`!{sys.executable} -m pip install --quiet <root>`); outside a checkout
    it installs from PyPI. Every command runs as `!{sys.executable} -m soundtouch_watchdog ...`
    (a `!` line is a subprocess and never sees the kernel's `sys.path`), followed by
    `assert _exit_code == <N>`.

## Owner gates

| Gate | Outward step                                                                                 | Task |
|------|----------------------------------------------------------------------------------------------|------|
| OG-1 | sign off the public content: the scan of the exact sha, the identities, any history decision | 9    |
| OG-2 | create the public GitHub repo `bitranox/soundtouch-watchdog`                                 | 10   |
| OG-3 | first push of `main` (and every later push of this repo, each after a scan of its exact sha) | 10   |
| OG-4 | branch protection on `main`                                                                  | 11   |
| OG-5 | PyPI Trusted Publisher (the owner enters the values in PyPI's web UI himself)                | 12   |
| OG-6 | the release: `make release` tags and pushes `v1.0.0`, CI publishes to PyPI                   | 13   |
| OG-7 | the mirror into `bitranox-skills`: commit there, scan of the lines it adds, push             | 14   |
| OG-8 | catalogue listing and any upstream announcement (optional)                                   | 15   |

## Owner questions, asked one at a time where the task needs them

Each is asked as its own message: the options, each option's upsides and downsides, a
recommendation and its reason; the executor waits for the answer before the next.

- **Q1a (Task 1): what the public repo carries of `docs/plans/`.** Shown with the pointers listed
  under Inputs, re-grepped at the time and quoted to the owner in the question (never into a
  tracked file). Stated plainly first: untracking a file or editing a line removes it from the
  tree only; every earlier commit still holds it, and the first push publishes every earlier
  commit. Options:
  - (a) Publish as is. Upside: no work, the design record is public as written. Downside: the
    lines listed are public for good, since history is append-only after the first push.
  - (b) Redact the tree only, keep history. Upside: small edits, no sha changes. Downside: it
    protects nothing; the same lines are one `git log -p` away in the published history.
  - (c) Redact the tree AND rewrite history before the first push (`git filter-repo
    --replace-text` with a private expressions file, on `main` after every branch is merged,
    with a verified backup bundle and the full pre-rewrite history pushed to a private remote
    first). Upside: the design record stays public and nothing listed is published; free before
    the first push; plans written from now on stay clean by the rule in both plans. Downside:
    every sha changes (open worktrees and branches are recreated; sha references inside the
    plans' text then point into the private backup); a one-time operation that must be proven by
    re-running the scan's liveness pair on the rewritten history; the private remote must be
    created by the owner in the Gitea web UI.
  - (d) Keep `docs/plans/` out of the public repo: drop it from history before the first push
    (same mechanics as (c)) and keep the plans in a private repo. Upside: nothing of the working
    record is public, and future plans need no redaction. Downside: the same sha rewrite as (c);
    the public repo loses its design record unless a sanitized design is written into
    `docs/systemdesign/`; future plans need a private home with history of their own.
  - Recommendation: (c), because (a) and (b) publish the same lines, the rewrite is free only now,
    and (c) keeps the design record that makes the repo readable while (d) adds a second private
    repo to maintain for every future plan.
- **Q1b (Task 1): `OPEN-WORK.md` and `handover.md`.** Both are tracked working records rewritten
  wholesale, and both carry site notes. Options: (a) keep them tracked and public; upside: their
  history is kept; downside: a public backlog of a private installation, rewritten daily. (b)
  untrack them (`git rm --cached`, add to `.gitignore`); upside: they stop changing in the public
  repo; downside: every earlier version stays in the published history, and from then on they have
  no history at all (a wholesale rewrite that loses items is undetectable). (c) untrack them AND
  drop them from history in the same rewrite as Q1a (c) or (d), keeping their history on the
  private remote, and have each rewrite copy the outgoing file aside first; upside: nothing
  published, history kept privately, erosion visible; downside: needs the Q1a rewrite and a
  copy-aside habit (or tool) on every rewrite. Recommendation: (c) if Q1a chose (c) or (d), else
  (b) with the copy-aside, because (a) publishes an installation's working notes for good.
- **Q5 (Task 4): coverage and quality badges.** CI does not depend on either (decision 16).
  Options: (a) add a codecov token secret for this repo and keep a codecov badge; upside: a
  visible coverage figure; downside: one more secret to store and rotate, and a badge that reads
  "unknown" until the first upload. (b) drop the codecov badge (the upload step then logs a
  warning and passes); upside: nothing to maintain; downside: no public coverage figure. (c) the
  qlty badge the same way: a qlty project for this repo, or no badge. Recommendation: (b) and no
  qlty badge for 1.0.0, because neither affects CI, both need an account-side setup the owner has
  to do by hand, and a badge can be added later without touching history.
- **Q2 (Task 9, conditional).** Asked only when Task 9 adjudicates a real leak in history that Q1
  did not already settle: rewrite before the first push (the only moment it is free), or not
  publish. Recommendation then: rewrite, as Q1a (c).

## Triage rows folded in (`.bitranox/sdd/final-review-triage.md`)

| Row / item                                                                    | Task |
|-------------------------------------------------------------------------------|------|
| 1 module_reference and CHANGELOG mention hello/logdemo; README stale          | 4, 5 |
| 2 `redact_captures.py` `_HEX12` misses separated MACs (guard half fixed)      | 2    |
| 3 `test_orion_unescaped_plus` docstring narrates a scratch-script search      | 3    |
| 4 `test_a_finding_carries_its_kinds_fix` is tautological: delete it           | 3    |
| 10 `classify_speaker` lacks WHY and Args/Returns, points at the plan          | 3    |
| 14 `classify_stream`/`playlist_targets`/`probe` lack Args/Returns             | 3    |
| 15 unreachable test collapses findings per subject: assert the exact list     | 3    |
| 21 `run_check`/`site_opener`/`load_watchdog_settings` lack Args/Returns       | 3    |
| 22 say "never raises" in the `ServiceReader.version` docstring                | 3    |
| 26 `render_check` repeats the per-speaker finding filter: extract a helper    | 3    |
| final review: README documents hello/logdemo, not `check`                     | 4    |
| final review: CONFIG.md names template paths, em dashes in rows               | 4    |
| final review: CHANGELOG is the template's history at 0.1.0                    | 5    |
| final review: docstrings point at plan tasks (reader.py, models.py, classify) | 3    |
| final review: commit `90d0e51` message has a non-ASCII arrow                  | 9    |

Rows 5-9, 11, 12, 13, 17, 18, 19, 25 were closed in M1 fix rounds or M2; rows 16, 20, 23, 24, 27
were dropped by the review. Task 3 re-checks each "closed" row against the code (status hygiene),
not against this table.

## Task outline

| #  | Task                                         | Delivers                                                                                                                                                                     |
|----|----------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| 1  | Repo hygiene for going public                | template scripts removed; private ignore rules in the tracked `.gitignore`, proven in a clone with a control; Q1a and Q1b asked and the tree-side of the answers applied     |
| 2  | Private-data scan tool                       | `scripts/private_patterns.py`, `scripts/private_data_scan.py` with tests (planted positives, word boundaries, allowlist, history, base64, own failures exit 2); triage row 2 |
| 3  | Last touch before public                     | docstrings state rules, not plan tasks; triage rows 3, 4, 10, 14, 15, 21, 22, 26; a test that no `src/` docstring or comment names a plan task                               |
| 4  | User docs                                    | README, INSTALL, CONFIG and the compose example rewritten; known limit (firmware 20); Q5 applied; tests: CONFIG names every shipped key, README every command, links resolve |
| 5  | Project docs, licence check and the notebook | CHANGELOG 1.0.0, ai-transparency (MIT, this project), ai-stance, SECURITY, CONTRIBUTING, DEVELOPMENT, `module_reference.md`; the notebook runs as CI runs it; licence test   |
| 6  | Skill baseline (RED)                         | scenarios and their recorded baseline answers without the skill, contamination-checked for memory and for the installed decloud plugin                                       |
| 7  | Skill and plugin files (GREEN)               | `skills/soundtouch-watchdog/SKILL.md`; `.claude-plugin/plugin.json`, `marketplace.json`; version-equality test; the licence test requires `plugin.json`; baseline passes     |
| 8  | Version 1.0.0 and preflight                  | version 1.0.0 everywhere; `make test` and `make test-all` green; Windows preflight; a built-wheel smoke install                                                              |
| 9  | Pre-push proof (OG-1)                        | everything merged and `main` fast-forwarded; Q1's history rewrite if chosen; the scan of `main`'s exact sha, liveness pair first; every hit adjudicated; owner sign-off      |
| 10 | Create the repo, first push, CI (OG-2, OG-3) | `bitranox/soundtouch-watchdog` public; `main` pushed at the signed-off sha; CI green on Linux, macOS and Windows by sha and workflow                                         |
| 11 | Branch protection (OG-4)                     | force-push and deletion blocked on `main`, enforced on admins; read back                                                                                                     |
| 12 | Trusted Publisher (OG-5)                     | the owner adds the pending publisher; the values handed over exactly; no token secret at repo or `pypi` environment level                                                    |
| 13 | Release 1.0.0 (OG-6)                         | `make release`; release workflow green; PyPI serves 1.0.0 on the JSON API and the simple index; a clean `uvx` smoke from PyPI; the compose example's pin works               |
| 14 | Central mirror (OG-7)                        | the skill mirrored as `infra-soundtouch-watchdog` with the three divergences, `MIRRORED_SKILLS` entry, plugin bump, `repo-gate.py --mirrors` clean, scanned, pushed          |
| 15 | Listing and close-out (OG-8)                 | optional catalogue PR; OPEN-WORK and the review log updated; the home site moved to the released version (owner's own infra, his call)                                       |

Interfaces:

- `scripts/private_patterns.py`: the scan's structural patterns as compiled `re.Pattern` constants
  and `find_structural(text: str) -> list[tuple[str, str]]` (rule name, matched value); no import
  of anything under `tests/`.
- `scripts/private_data_scan.py`:
  `main(argv: Sequence[str] | None = None) -> int`; CLI
  `private_data_scan.py [--repo <path>] [--rev <sha>] [--history] [--diff <base>..<sha>] [--path <dir>] [--terms <file>] [--allow <file>] [--json]`
  (`--repo` defaults to the current directory; `--diff` scans only the lines the range adds in
  `--repo`, every file the range touches, for a commit in another repository such as the central
  mirror's; `--path` scans the files under a directory without git);
  `scan_text(text: str, *, where: str, terms: Terms, allow: Allowlist) -> list[Hit]`;
  `@dataclass(frozen=True) class Hit`: `where: str` (path at sha, blob id, `commit:<sha>:message`,
  `ref:<name>`, `identity:<sha>`), `rule: str`, `excerpt: str` (the match masked to its first two
  characters, so the report is not itself a leak); `Terms.load(path) -> Terms` (one literal per
  line, `#` comments; matched case-insensitively on word boundaries; a missing, unreadable or
  empty file is exit 2, never "clean"); `Allowlist` entries are `<exact value> <tab> <reason>`. `main` catches its own
  failures (import, I/O, a non-zero `git`) and returns 2.
- `tests/test_private_data_scan.py`: planted positives per rule (plain, uppercase, separated MAC,
  inside a base64url Orion blob, in a commit message, in an author email of a scratch repo), each
  must be found; a deny-list word inside a longer word is NOT a hit; an allowlisted value with
  reason is not a hit; a missing terms file and an empty one each exit 2; a scan whose `git`
  fails exits 2; `--path` over a directory with one planted literal finds it; `--diff` over a
  scratch commit that adds one planted literal to a file outside any skill directory finds it,
  and does NOT report a literal the range leaves untouched; every value the redactor replaces in
  a planted corpus is found by the scan; every module-level compiled pattern in
  `redact_captures.py` and in `private_patterns.py` has at least one planted case (the
  enumeration test).
- `tests/test_release_metadata.py`: plugin.json version == pyproject version ==
  `__init__conf__.version`; marketplace.json names one plugin with `source: "."`; every licence
  claim in tracked Markdown and notebooks is MIT and matches `LICENSE`, `pyproject.toml` and
  `plugin.json`; every relative link in tracked Markdown resolves; CONFIG.md names every key of the
  shipped `60-watchdog.toml`; README names every command `soundtouch-watchdog --help` lists.
- `skills/soundtouch-watchdog/SKILL.md`: frontmatter `name: soundtouch-watchdog`, a `description`
  that starts "Use when"; sections per the design: choose the install path (compose or
  `uv tool install` plus `install-service`), SMTP and ntfy with `test-alert` (warn that a public
  ntfy topic is readable by anyone who guesses it; prefer a token or a self-hosted server), make
  the first run a good one (it becomes last-known-good), read an alert and do the named fix,
  `accept` after a deliberate preset change, the heartbeat and dead-man URL, repair ("not in this
  version"; M3 rewrites this section), and when to go to `soundtouch-decloud` instead. The repo-only
  self-install blockquote (`/plugin marketplace add bitranox/soundtouch-watchdog` then
  `/plugin install soundtouch-watchdog`).

---

## Detailed steps, up to the first checkpoint (C4 = OG-1)

Tasks 1-8 are local and may run during C2's week; Task 9 waits for C2 to close (decision 2).
Tasks 10-15 stay at outline level; each is behind a gate, and its steps are written into the
gate's question when it is reached.

Conventions for every task: work in the M4 worktree (created from `main` once M2 is merged, with
`bitranox:git-worktrees`); `make test` is the gate (read its trailing envelope and exit code);
commit by path with `git commit -F <file under .bitranox/sdd/>`; no AI attribution; ASCII only;
no figure, count or name from the owner's sites in any tracked file.

### Task 1: Repo hygiene for going public

**Files:**
- Delete: `rename.sh`, `rename_dry.sh`, `reset_git_history.sh`
- Modify: `.gitignore` (add `docs/plans/*.local.md`, `*.local.txt`, `.bitranox/`)
- Modify (per Q1b): untrack `OPEN-WORK.md`, `handover.md` with `git rm --cached` and add both to
  `.gitignore`

**Out of scope:** `.git/info/exclude` (keep its line; the `.gitignore` entry is what a clone gets);
`.github/` (template-managed); any history rewrite (Task 9 Step 1 performs the one Q1 chose,
after every branch is merged).

**STOP conditions:** a file listed for deletion is referenced by the Makefile, CI or a doc (grep
first); Q1a or Q1b is not answered.

- [ ] **Step 1:** `git grep -n -e rename.sh -e rename_dry -e reset_git_history` over the tree;
  expected: only README/DEVELOPMENT mentions, which Tasks 4-5 rewrite.
- [ ] **Step 2:** ask Q1a, then Q1b (one decision per message, as listed above, the disclosure
  pointers re-grepped at the time); record both answers in `EXECUTION-USER-REVIEW.md`. If Q1a is
  (c) or (d), ask the owner to create the private Gitea repo for the pre-rewrite history now (it
  must exist before Task 9 Step 1).
- [ ] **Step 3:** delete the three scripts, extend `.gitignore`, apply Q1b's tree side
  (`git rm --cached` where chosen); Q1a's tree-side redaction, if chosen, is done here too, in its
  own commit, without writing any removed line anywhere tracked. Every path a later history
  rewrite will drop (Q1a (d): `docs/plans/`; Q1b (c): the two records) is untracked here with
  `git rm --cached` and ignored, so the pre-rewrite tip no longer tracks it and Task 9 Step 1's
  `git reset --hard` leaves it on disk; under Q1a (d) the plans are committed to the private
  plans repo from then on. Whatever Q1a decides, the tree line outside `docs/plans/` named under
  Inputs (`tests/fixtures/README.md`) is reworded here to say only that the fixture is synthetic.
- [ ] **Step 4:** `make test`, then commit the changed paths by name.
- [ ] **Step 5:** prove the ignore rules from the COMMITTED `.gitignore`, not the local exclude
  (a clone takes committed history only, so this runs after Step 4): `git clone --branch <M4
  branch> <worktree> <scratch>` in the session scratchpad, so the clone checks out the commit
  that holds the new `.gitignore` whatever HEAD the source advertises, and assert
  `git -C <scratch> rev-parse HEAD` equals the sha Step 4 committed; create `docs/plans/x.local.md`, `.bitranox/sdd/y.md`,
  `z.local.txt` AND the control `docs/plans/control.md`; `git -C <scratch> status --porcelain
  --untracked-files=all` must print exactly one line, `?? docs/plans/control.md`. Nothing printed
  means the probe is broken; more than one line means a rule is missing. Remove the scratch clone.

### Task 2: Private-data scan tool

**Files:**
- Create: `scripts/private_patterns.py`, `scripts/private_data_scan.py`,
  `tests/test_private_data_scan.py`
- Modify: `tests/fixtures/redact_captures.py` (separated MACs, triage row 2),
  `tests/test_fixtures_redacted.py` (import the structural patterns from `private_patterns` by bare
  module name instead of keeping its own copies)
- Create (untracked, never committed): `.bitranox/private-terms.local.txt`,
  `.bitranox/private-allow.local.txt`

**Interfaces:** as listed above.

**Out of scope:** the fixtures themselves (already redacted and guarded); `.github/`.

**STOP conditions:** the raw captures (`docs/plans/*captures.local.json`) or the private context
file are not present on this machine (the literal list cannot be built: ask the owner); any
planted positive is not found after one fix attempt.

- [ ] **Step 1: RED tests first.** Write `tests/test_private_data_scan.py` with one planted
  positive per rule: an address in each RFC 1918 range, a MAC unseparated, colon-separated and
  dash-separated in both cases, a 12-hex id not starting `F0F0`, a deny-list literal in mixed
  case, the same literal inside a base64url `data=` payload, a hit in a commit message and in an
  author email of a scratch repo made by the test; the same deny-list literal embedded in a longer
  word, which must NOT be a hit; one allowlisted value with its reason that must NOT be a hit; a
  missing terms file and an empty one that must each exit 2; a `--repo` that is not a git
  repository, which must exit 2 (not 1); a `--diff` range over a scratch commit (one planted
  literal added, one pre-existing literal left untouched: found and not reported respectively);
  a planted corpus run through the redactor whose every replaced value the scan must find; and
  the enumeration test (every module-level compiled pattern in `redact_captures.py` and in
  `private_patterns.py` named in the planted-case mapping; prove it can fail by adding a
  throwaway compiled pattern to `redact_captures.py` with the `mutation_arm` jig and requiring
  the test to name it). EVERY planted value is assembled from parts at run time (for example
  `".".join(["10", "1", "2", "3"])`), so the test source itself never matches the scan it tests;
  Task 9's run over the tree is the proof that it does not. Run
  `.venv/bin/python -m pytest tests/test_private_data_scan.py -v`: every test fails (modules
  missing).
- [ ] **Step 2: implement** `private_patterns.py` then `private_data_scan.py` until the tests pass;
  history mode walks `git rev-list --objects --all`, reads each blob once with
  `git cat-file --batch`, lists messages with `git log --all --format=%H%x00%B%x00`, refs with
  `git for-each-ref`, identities with `git log --all --format=%H%x00%an%x00%ae%x00%cn%x00%ce`;
  file names with `git ls-files -z` (never the quoted default form); every `git` call runs with
  `LC_ALL=C` and a checked return code. Run the script once as a script
  (`.venv/bin/python scripts/private_data_scan.py --help`) to prove it imports its patterns
  outside pytest.
- [ ] **Step 3: triage row 2.** Widen `_HEX12` in `redact_captures.py` to separated MACs, with a
  test that a separated MAC is redacted; re-run the redactor on the raw captures into the session
  scratchpad and diff against `tests/fixtures/`: expected no change (the fixtures had none), and
  record that.
- [ ] **Step 4: build the deny-list** (untracked): harvest every device id, MAC, serial, account id,
  speaker name, IP address and host name from the raw captures and the private context file with
  a small scratch script (session scratchpad, not the repo); add the owner's site and room names
  and the private guard's file names; write one per line into
  `.bitranox/private-terms.local.txt`. Add the old deadline test's blackhole address (copy it from
  `git show 62307b0`) with the reason "unrouted silent peer of an earlier deadline test" to
  `.bitranox/private-allow.local.txt`.
- [ ] **Step 5:** `make test`; commit the tool, its patterns, its tests and the redactor fix by
  path.

### Task 3: Last touch before public

**Files:** `src/soundtouch_watchdog/adapters/speaker/reader.py`,
`src/soundtouch_watchdog/adapters/aftertouch/models.py`, `src/soundtouch_watchdog/domain/classify.py`,
`src/soundtouch_watchdog/domain/findings.py` (the `repairable` docstring points at "the M3
checkpoint": state that this version performs no repair and that the property is not consulted;
the set itself is narrowed RED-first in M3 Task 3, after C2 confirmed correction 9),
`src/soundtouch_watchdog/adapters/config/watchdog.py` (a comment names "Task 15a"),
`src/soundtouch_watchdog/domain/streams.py` or wherever `classify_stream`, `playlist_targets`,
`probe` live, `src/soundtouch_watchdog/application/check.py`,
`src/soundtouch_watchdog/adapters/site_access.py`, `src/soundtouch_watchdog/application/ports.py`,
`src/soundtouch_watchdog/adapters/cli/render_check.py`, `tests/test_locations.py`,
`tests/test_findings.py`, `tests/test_read_site.py`, and a new `tests/test_docstrings_state_rules.py`.

**STOP conditions:** a row the table calls open is already fixed in the code (record it, do not
redo it); a docstring cannot state its rule without reading a plan (the rule belongs in the code:
write it there).

- [ ] **Step 1: RED.** `tests/test_docstrings_state_rules.py` walks `src/` (docstrings with `ast`,
  comments with `tokenize`, since comments are not in the AST) and fails on any match of `\bTask \d|\bsee the (plan|M\d)|\bplan task\b|\bcheckpoint C\d`.
  Run it: expected FAIL naming `reader.py`, `models.py`, `classify.py`, `findings.py`,
  `watchdog.py`.
- [ ] **Step 2:** rewrite each named docstring to state the rule itself (WHY, Args, Returns, Raises
  where applicable: rows 10, 14, 21, 22); ruff's `D417` is the check for Args completeness.
- [ ] **Step 3:** rows 3 (reword the docstring to what the literals prove), 4 (delete the
  tautological test), 15 (assert the exact finding list per subject), 26 (extract the per-speaker
  filter into one helper used twice).
- [ ] **Step 4:** `make test`; commit by path.

### Task 4: User docs

**Files:** `README.md`, `INSTALL.md`, `CONFIG.md`, `docs/examples/compose.yml` (or wherever M2
Task 17 placed the compose example: read it, do not move it), `tests/test_release_metadata.py`
(the doc tests of this task).

**Content (the facts come from the code and the shipped config, never typed from memory):**

- README: what it watches and why (the three things of the design), what it is not (migration is
  `soundtouch-decloud`), both install paths, a five-command quick start (`config-deploy`, edit,
  `test-alert`, `check`, `serve` or `install-service`), what an alert looks like, `accept`, exit
  codes 0/1/2/78, `--json`, the heartbeat, "repair is not in this version", known limits (no
  firmware-20 speaker has been watched live; decision 14), security notes (ntfy public topic
  warning; secrets from environment or a 0600 file, never argv), badges for
  `bitranox/soundtouch-watchdog` as Q5 decided.
- INSTALL: compose beside AfterTouch on the pinned uv image running
  `uvx soundtouch-watchdog==<version> serve` (correction 8), host networking where AfterTouch uses
  it, the state volume; Linux with `uv tool install soundtouch-watchdog` then `install-service`
  (C1 decision 3), and why `uv tool` (a host without ensurepip cannot make a venv: C1 decision 4);
  Windows and macOS: `check` and `serve` in the foreground, no service installer.
- CONFIG: every `[watchdog.*]` key with its default and meaning, generated from or checked against
  `60-watchdog.toml`; environment variable names (`SOUNDTOUCH_WATCHDOG___...`); which keys are
  secrets and how they are redacted (`secret_url`).

- Note 2026-12-05 (backlog [62], commit bb736f5 and the test fixes after it): `tests/test_release_metadata.py` already holds the repo-slug and install-name check; this step extends that file with the remaining checks.
- [ ] **Step 1: RED.** In `tests/test_release_metadata.py`: CONFIG.md names every key of the
  shipped `60-watchdog.toml` (flattened); README names every command in `soundtouch-watchdog
  --help`; every relative link in tracked Markdown resolves; no badge or link names
  `soundtouch_watchdog` as a repo or PyPI name. Run: FAIL on the template text.
- [ ] **Step 2:** ask Q5; write the three docs; run `bitranox:write-humanize-en` over the README
  narrative and INSTALL prose; reformat tables with `bitranox:docs-md-table-formatting`.
- [ ] **Step 3:** execute every command example in README and INSTALL against the installed
  package in the session scratchpad (an API doc is verified by executing its examples and
  asserting on the output), with a config whose `service_url` is a closed local port: expected
  the documented exit codes (for example `check` exits 2 with the service down, `serve` without a
  notifier exits 78).
- [ ] **Step 4:** `make test`; commit by path.

### Task 5: Project docs, licence check and the notebook

**Files:** `CHANGELOG.md`, `ai-transparency.md`, `ai-stance.md`, `SECURITY.md`,
`CONTRIBUTING.md`, `DEVELOPMENT.md`, `docs/systemdesign/module_reference.md`,
`notebooks/Quickstart.ipynb`, `tests/test_release_metadata.py` (licence test).

- Note 2026-12-05 (backlog [70], commit 4818cf1): the licence test of this step and the rewritten `ai-transparency.md` exist; this task extends them. Known gaps for this step: a licence statement wrapped over two lines, a dual-licence line naming MIT, MPL/ISC, German "Lizenz", a third-party dependency licence line (false positive), the scan skipping without a git checkout, and a PEP 639 SPDX license string beside the MIT classifier.
- [ ] **Step 1: RED licence test.** Every statement of THIS project's licence in tracked Markdown
  and notebooks (a line naming a licence: MIT, AGPL, GPL, Apache, BSD, "Affero", together with
  "licen") must say MIT, and `LICENSE` and `pyproject.toml` (`license` and classifier) must agree;
  `.claude-plugin/plugin.json` is checked when it exists (Task 7 Step 1 turns that into a
  requirement). Known negative the test must NOT flag: "MIT Technology Review" in `ai-stance.md`
  (a publication, not a licence); keep it as a pinned case. Run: FAIL on `ai-transparency.md`,
  which today declares the GNU AGPL v3.
- [ ] **Step 2:** `CHANGELOG.md` restarted: header, `[Unreleased]`, `[1.0.0]` with what version 1
  does and its known limit (decision 14) (row 1, final-review CHANGELOG item).
  `ai-transparency.md` rewritten for THIS project (what was AI-assisted, human authority, MIT),
  its content checked sentence by sentence against this repo (it describes another project today,
  under another licence). `ai-stance.md`, `SECURITY.md`, `CONTRIBUTING.md`, `DEVELOPMENT.md`:
  remove template claims that are not true here (for example `make menu`), keep what is.
- [ ] **Step 3:** `module_reference.md` regenerated on the lean structure of
  `bitranox_template_py_cli/docs/systemdesign/module_reference.md` (not on an older sibling),
  listing this package's modules as built (row 1: no hello/logdemo).
- [ ] **Step 4: the notebook.** Rewrite `notebooks/Quickstart.ipynb` to what CI can run without a
  speaker and without this repo existing on GitHub: the bootstrap of decision 17 (install the
  checkout it finds above the working directory, else PyPI), then `--version`, `--help`,
  `config-deploy --target user` into a temp dir, `check` against a closed port (expected exit 2),
  each as `!{sys.executable} -m soundtouch_watchdog ...` followed by `assert _exit_code == <N>`
  (IPython's `!` never raises). Every command the notebook calls exists in the CLI as built
  (today `hello` does not; a deliberate-failure demo such as the hidden `fail` asserts its
  non-zero code), and no `git+https://github.com/...` URL survives. Run it exactly as CI does: from the repo root, in a fresh
  scratch venv holding only `nbclient nbformat ipykernel jupyter_client`, the same
  `NotebookClient(..., kernel_name='python3', allow_errors=False).execute()` snippet the workflow
  runs (read it from `.github/workflows/`, do not retype it). Then mutate one expected code and
  require the run to fail on that cell (proof the asserts bite).
- [ ] **Step 5:** `make test`; commit by path.

### Task 6: Skill baseline (RED)

REQUIRED SUB-SKILL: `bitranox:meta-skill-writer` (baseline first).

**Files:** `skills/soundtouch-watchdog/.skillwriter/` (the skill-writer's working files, not
shipped), scenarios and recorded answers.

- [ ] **Step 1:** write five scenarios from the design's skill list: (a) an owner with AfterTouch
  in Docker Desktop on Windows asks how to install the watchdog; (b) an owner wants phone alerts
  and proposes a public ntfy topic; (c) an alert says `account-short` on every speaker of one
  account after the owner deleted a station in the player; (d) the watchdog was installed while every speaker was
  already short; (e) an owner asks the watchdog to "just fix the presets".
- [ ] **Step 2:** run each on `bitranox:baseline-probe` without the skill; record the answers.
  Check contamination two ways. Memory: `redcheck.py --corpus-cascade <the directory the probe
  inherits>`; an INHERITED hit means this machine's own memory teaches the answer; then run the
  probe from a directory outside the softdev tree, or change to a text check of the skill for that
  scenario. Plugins: the installed `soundtouch-decloud` plugin is visible to the probe's Skill tool
  from any directory, so changing directory does not remove it; record whether each baseline
  answer loaded or cites it, and judge a scenario whose right answer that skill teaches (anything
  about migration) as contaminated rather than as a skill-free baseline.
- [ ] **Step 3:** list what each baseline got wrong (the skill's content), and commit the
  scenarios (not the answers if they quote private context).

### Task 7: Skill and plugin files (GREEN)

**Files:** `skills/soundtouch-watchdog/SKILL.md`, `.claude-plugin/plugin.json`,
`.claude-plugin/marketplace.json`, `tests/test_release_metadata.py`.

- [ ] **Step 1: RED.** Version-equality and marketplace-shape tests (interfaces above), and the
  licence test's `plugin.json` check changed from "when it exists" to "must exist and say MIT":
  FAIL, the files do not exist.
- [ ] **Step 2:** `plugin.json` and `marketplace.json` modelled on `soundtouch-decloud`'s (name
  `soundtouch-watchdog`, `source: "."`, license MIT, homepage and repository
  `https://github.com/bitranox/soundtouch-watchdog`, version = package version), written with
  `json` and read back (never hand-typed).
- [ ] **Step 3:** write `SKILL.md` to close exactly the gaps Task 6 recorded; humanize; ASCII.
- [ ] **Step 4:** re-run the five scenarios WITH the skill on `bitranox:baseline-probe`: the probe
  has no Read tool and this skill is not installed, so "with the skill" means the SKILL.md text
  inlined in the probe's prompt. Each must now be right. A scenario still wrong is a skill defect:
  fix and re-run. Apply Task 6's plugin-contamination judgement again.
- [ ] **Step 5:** `make test`; commit by path.

### Task 8: Version 1.0.0 and preflight

- [ ] **Step 1:** set the version to 1.0.0 with `make bump-major` (0.1.0 -> 1.0.0). Then
  `git status --porcelain` may show only `pyproject.toml` (version, and any dependency floor bmk
  raised), `src/soundtouch_watchdog/__init__conf__.py`, `.claude-plugin/plugin.json`,
  `CHANGELOG.md` and the `Makefile` (bmk regenerates it on every make call); any other path is a
  STOP. `CHANGELOG.md` must hold exactly one `## [1.0.0]` heading (merge a section the bump added
  into Task 5's entry). The version-equality test is the check that all three files agree,
  whatever the plan or bmk's docs claim about which files a bump touches.
- [ ] **Step 2:** `make test` then `make test-all` (every declared Python version); read each RC
  from its log.
- [ ] **Step 3: Windows preflight.** Copy the tree to the Windows dev box as the workspace
  reference fact describes (tar plus scp; `.venv-win`; run the gate with `.venv-win\Scripts\python.exe`
  directly); run pytest and pyright there. Every Windows-only failure is fixed here with a test,
  not left for CI.
- [ ] **Step 4: wheel smoke.** `uv build` into the session scratchpad; `uv tool install --no-cache
  <wheel>` into a scratch tool dir; `soundtouch-watchdog --version` prints 1.0.0; `serve` with no
  notifier exits 78; `check` against a closed port exits 2. Uninstall.
- [ ] **Step 5:** commit the version bump by path (the paths Step 1 allowed).

### Task 9: Pre-push proof and OG-1 (checkpoint C4)

**Starts only when:** C2 is closed and recorded, and every fix C2 required is merged (decision 2).

- [ ] **Step 0: one history, on `main`.** Merge every open branch that is to be published into
  `main` (M2 fixes first, then the M4 branch, rebased onto `main` if needed so the merge is a
  fast-forward), in the main checkout with `git merge --ff-only`; no other branch or worktree
  holds unmerged work that is meant for the public repo. Record `git rev-parse main` (full sha).
- [ ] **Step 1: Q1's history rewrite, only if Q1a or Q1b chose one.** Write a backup bundle of
  every ref and verify it (`git bundle verify`); push the full pre-rewrite history to the private
  Gitea remote with `git push --all` and `git push --tags` (not outward; no gate, no scan: Global
  Constraints); run the rewrite on `main` in a fresh clone with the private expressions or path list (never tracked); record the clone's
  new `git rev-parse main`. Run Step 2's liveness pair against the rewritten clone BEFORE
  trusting it. Then make the main checkout hold the rewritten history and nothing else, each
  sub-step checked before the next:
  1. In the main checkout, `git status --porcelain` shows no tracked change, `git stash list` is
     empty (the stash is shared with other sessions: STOP and ask, never drop an entry), and
     `git worktree list` shows the main checkout only (remove each other worktree, whose branch
     Step 0 merged; STOP on one with unmerged work).
  2. List every ref with `git for-each-ref --format='%(refname)'` into a file in the session
     scratchpad. Before deleting anything, prove each branch and tag other than `main` is kept:
     `git merge-base --is-ancestor <ref> main`, or `git ls-remote <gitea> <ref>` names the same
     sha (this listing is how the backup push's `--all` and `--tags` are checked); a ref that is
     neither is a STOP. Then delete each one except `refs/heads/main` from that list with
     `git update-ref -d` (other branches, every tag, the Gitea remote's tracking refs, any `refs/original/` or
     `refs/notes/`), then `git remote remove` the Gitea remote (the backup lives there; its
     tracking refs would keep the old history reachable).
  3. `git fetch --force --update-head-ok <rewritten clone> '+refs/heads/main:refs/heads/main'
     '+refs/tags/*:refs/tags/*'`. Before resetting, assert `git diff --name-only
     --diff-filter=D <Step 0's pre-rewrite sha> main` is empty: a path tracked at the pre-rewrite
     tip and absent from the rewritten one would be deleted from disk by the reset, ignored or
     not (Task 1 Step 3 untracks every path the rewrite drops, so a hit is a STOP; nothing has
     touched the working tree yet). Then `git reset --hard main` (tracked files follow the
     rewritten tip; git-ignored files are left alone).
  4. `git reflog expire --expire=now --all` then `git gc --prune=now`, so no reflog keeps an old
     commit reachable.
  5. Assert: `git for-each-ref` lists exactly the clone's refs; `git rev-list --all` equals the
     clone's `git rev-list --all` as sets; the pre-rewrite `main` sha recorded in Step 0 is no
     longer an object (`git cat-file -e <sha>` fails). Record the new `git rev-parse main`; it is
     the sha Steps 2 to 5 sign off.
- [ ] **Step 2: liveness pair first.** Clone `main` into the session scratchpad, plant the
  LAST literal of `.bitranox/private-terms.local.txt` (copied by a script, never typed or
  echoed; the last one, so a file truncated or read only in part fails the pair) in a new
  commit's file AND in its message, run
  `.venv/bin/python scripts/private_data_scan.py --repo <clone> --history --terms
  .bitranox/private-terms.local.txt --allow .bitranox/private-allow.local.txt --json` against the
  clone: expected exit 1 AND both planted hits named in the JSON (`where` of the file and of
  `commit:<sha>:message`). Exit 1 without both names, exit 0 or exit 2 means the instrument is
  broken: stop.
- [ ] **Step 3: the real scan.** Run the same command with `--rev <main's sha> --history` in the
  main checkout. Expected: exit 0, or hits that are each adjudicated in the report
  (`.bitranox/sdd/pre-push-scan.local.md`, git-ignored): real leak (fix before anything else: in
  the tree by a commit, then back to Step 0; in history only by a rewrite, which is Q2) or a false
  positive (add to the allowlist with a reason, re-run).
- [ ] **Step 4: tracked-file review by eye** for what no pattern catches, over every tracked file
  at that sha, the plans included: no site names, site or speaker counts, measured figures from
  the owner's sites, incident times, private file names or per-site cadences, and no description
  of the owner's private monitoring (its rules, its behaviour, what it found) or of its incidents
  (what happened, how long, how often; one sentence that a recorded incident spread one wrong
  write account-wide is the most a tracked file says), except what the owner explicitly chose to
  publish at Q1a (a). Any other line found is a real leak (Step 3's
  rule).
- [ ] **Step 5: OG-1.** Ask the owner to sign off, one decision per message: the scanned sha, the
  scan result and the adjudicated hits; the author and committer identities history will publish
  (listed by the scan's identity pass); the `90d0e51` arrow reported with the recommendation to
  leave it (decision 13); Q2 only if Step 3 found a real leak in history. Record the answers in
  `EXECUTION-USER-REVIEW.md`.

**Checkpoint C4 = OG-1 signed off AND C2 clean.** Nothing below starts before both.

### Tasks 10-15 (outline; each step list goes into its gate's question)

- **Task 10 (OG-2, OG-3).** Show `gh repo create bitranox/soundtouch-watchdog --public
  --description "<humanized one line>" --source <main checkout> --remote origin` and wait. Before
  showing the push, assert `git rev-parse main` equals the sha OG-1 signed off; if not, Task 9
  runs again on the new sha. Then show the push of `main` and wait. After the push: watch CI with
  the toolbox `ci_wait` jig by the full 40-character sha and each workflow name, never
  `gh run list --limit 1`. A red job is read from its step log (a cancelled job with zero steps is
  an Actions outage, not code); fixes are new commits, each scanned on its exact sha (Task 9
  Steps 2-3, cheap with `--rev <sha> --history`) before its own OG-3 question.
- **Task 11 (OG-4).** Show and, on yes, apply
  `{"required_status_checks":null,"enforce_admins":true,"required_pull_request_reviews":null,"restrictions":null,"allow_force_pushes":false,"allow_deletions":false}`
  to `repos/bitranox/soundtouch-watchdog/branches/main/protection` with `gh api -X PUT ... --input -`;
  read it back with `gh api` and compare field by field.
- **Task 12 (OG-5).** Hand the owner the exact values for a PyPI pending publisher: owner
  `bitranox`, repository `soundtouch-watchdog`, workflow `default_release_public.yml`, environment
  `pypi`. The owner enters them himself (web UI only, 2FA); never ask for his PyPI password.
  Confirm no `PYPI_API_TOKEN` secret exists at either level the workflow reads: `gh secret list`
  (repository) AND `gh secret list --env pypi` (environment); a token at either level makes the
  upload use it.
- **Task 13 (OG-6).** Show `make release` (it tags the CURRENT version, 1.0.0, and pushes the tag);
  on yes, record `git rev-parse main`, run it, and assert it made no commit of its own: `git
  rev-parse main` is unchanged, `git rev-parse v1.0.0^{commit}` equals the sha OG-1 signed off,
  and `git status --porcelain` shows at most the regenerated `Makefile` (bmk rewrites it on every
  call; it goes into the next commit, which is scanned before its own push). A new commit, a
  raised dependency floor in a commit, or a tag on another sha is a STOP before anything else; watch `default_release_public.yml` by sha; then poll the PyPI JSON API AND the
  simple index until both list 1.0.0 (the JSON API can lag a green publish; never delete or re-cut
  a version on that evidence); smoke `uvx --no-cache soundtouch-watchdog@1.0.0 --version` in a
  fresh environment; start the compose example once with its pinned version where the owner
  chooses. For 1.1.0 (M3 Task 12): `make bump-minor` there first, then Task 9 Steps 0 and 2-5 on
  the exact sha, Task 10's push, then these steps, each gate asked again.
- **Task 14 (OG-7).** In the `bitranox-skills` clone: copy `skills/soundtouch-watchdog/` to
  `plugins/bitranox/skills/infra-soundtouch-watchdog/`, re-apply the three divergences, add the
  pair to `MIRRORED_SKILLS` in `plugins/bitranox/hooks/repo-gate.py`, bump
  `plugins/bitranox/.claude-plugin/plugin.json`, run `python3 plugins/bitranox/hooks/repo-gate.py
  --mirrors` (expected: the new pair "in sync", no drift anywhere); check `git status
  --porcelain` there (the untracked `infra-soundtouch-decloud/` leftover stays untouched) and
  commit there by path. Then scan exactly what the push publishes, through the same mode for
  the liveness pair and the real run, with the REAL terms file: first, in a scratch clone of the
  `bitranox-skills` clone in the session scratchpad, a scratch commit adds one file holding the
  LAST literal of `.bitranox/private-terms.local.txt`, copied by a script (never typed or
  echoed); `--repo <scratch clone> --diff HEAD~1..HEAD --terms <real file>` must exit 1 and name
  that file (exit 0 or 2 means the terms file is empty, truncated or unread: stop; the last
  literal is what makes a truncation visible, since any earlier one is still read from a file
  cut after it). Then, after `git
  fetch` in the clone, `--repo <bitranox-skills clone> --diff origin/<default branch>..<commit
  sha>` over every line the commit adds (the mirrored skill, `repo-gate.py`, `plugin.json`),
  expected exit 0. At the gate, assert the commit to be pushed is
  the scanned sha; show the push and wait. Remind the owner that open sessions need `/reload-plugins` (a built-in the agent
  cannot run).
- **Task 15 (OG-8).** Optional: a PR adding the plugin by link to `rohitg00/awesome-claude-code-toolkit`
  (rows inserted with a script, not the editor), and a note to the AfterTouch maintainer that the
  watchdog exists; each shown verbatim, humanized, and asked separately. Close-out: OPEN-WORK and
  the review log updated; moving the home site from the C2 build to the released version is the
  owner's own infrastructure and his call.

---

## Self-review (against the design, the MID plan and C1)

**Coverage.**

| Requirement                                                                 | Plan                                      |
|-----------------------------------------------------------------------------|-------------------------------------------|
| Skill with `bitranox:meta-skill-writer`, baseline, write, baseline (design) | Tasks 6-7                                 |
| Skill content list (design "Install and the skill")                         | Task 7 interface                          |
| ntfy public-topic warning (design open question)                            | Tasks 4, 7; scenario (b)                  |
| README, INSTALL, CONFIG, ai-transparency rewritten, licence checked         | Tasks 4-5, licence test                   |
| `.claude-plugin/plugin.json` and `marketplace.json` (MID)                   | Task 7                                    |
| Plugin version bump on every shipped change (design "Release")              | decision 9, version-equality test         |
| Branch protection (design, marketplace rule)                                | Task 11, OG-4                             |
| Repo created only with the owner's confirmation (M1 constraint)             | OG-2                                      |
| PyPI through `make release` once the live week is clean                     | decisions 2, 14, Task 13, C4              |
| Release after M2, repair later as a minor (C1 decision 1)                   | decision 1, Task 13 covers 1.1.0          |
| Install docs: compose on the pinned uv image; `uv tool` without ensurepip   | Task 4 (corrections 8, C1 decision 4)     |
| No private data in any tracked file or in history before the first push     | Tasks 1 (Q1), 2, 9, OG-1                  |
| Every push scanned on its exact sha                                         | Global Constraints, Tasks 9, 10, 13, 14   |
| Every outward step an owner gate                                            | OG-1 to OG-8, Global Constraints          |
| Central mirror                                                              | Task 14, OG-7, decision 15                |
| Parked triage rows for M4                                                   | triage map, Tasks 2-5, 9                  |
| First CI run green (notebook, Windows)                                      | Task 5 Step 4, decision 17, Task 8 Step 3 |

**Placeholder scan.** No TBD. Tasks 10-15 are outlined on purpose: each is a gate whose exact
commands are shown to the owner when reached; the commands are named here already.

**Type consistency.** `Hit`, `Terms`, `Allowlist` are used only by Task 2 and Task 9; the
patterns live in `private_patterns.py` and are imported by the scan and the fixture guard only;
the version-equality test reads the same three files Task 8 bumps; the skill name
`soundtouch-watchdog` is the same in `SKILL.md`, `plugin.json`, `marketplace.json` and the
self-install line, and the mirror's name is `infra-soundtouch-watchdog` everywhere.

**Adversarial pass (run after the first draft; what it found and what changed):**

1. The first draft scanned the working tree only. A value removed from the tree stays in every
   earlier blob, and the push publishes them all. Fixed: history mode covers every blob, message,
   ref and identity (Task 2), and OG-1 is placed before the only moment a rewrite is free.
2. The first draft's scan reused the redactor's patterns only, so it could not find what the
   redactor missed (a verifier sharing the fixer's list confirms the fixer ran). Fixed: literal
   values harvested from the raw captures, base64 decoding, a scan-finds-what-the-redactor-replaces
   test, and a liveness pair in Task 9.
3. The first draft pushed and let CI find the notebook. The notebook calls a removed command, so
   the first public CI run would have been red. Fixed: Task 5 Step 4, with a mutation proving the
   asserts bite.
4. `docs/plans/*.local.md` was protected only by `.git/info/exclude`. A second clone (the Windows
   preflight copy, a worktree on another machine) would have offered the private context to
   `git add -A`. Fixed: decision 5, proven in a scratch clone.
5. The first draft had the release before the central mirror and the mirror unguarded; the
   `bitranox-skills` push is as public as this repo's. Fixed: OG-7.
6. The first draft kept the template CHANGELOG and edited its top. A reader would read the
   template's 1.7.2 history as this project's. Fixed: decision 3.
7. The report of a scan must not become a leak itself. Fixed: `Hit.excerpt` is masked and the
   report is git-ignored.
8. The first draft's scan tests held their planted MACs and addresses as literals, so Task 9's
   scan of the tree would have flagged the scan's own tests (and an allowlist entry for them would
   have blinded the scan to those shapes). Fixed: every planted value is assembled at run time.
9. The first draft's licence test flagged any licence word; `ai-stance.md` cites "MIT Technology
   Review", which a bare word match reads as a licence claim. Fixed: the test matches statements
   of this project's licence and pins that line as its known negative.
10. Comments are not in Python's AST, so a docstring check built on `ast` alone would have passed
    over the plan-task comment in `adapters/config/watchdog.py`. Fixed: `tokenize` for comments.
11. Task 9's liveness run needs to point the scan at a scratch clone; the first interface had no
    way to name the repository. Fixed: `--repo`.

**Second adversarial pass (after the review in `.bitranox/sdd/plans-review.md`; new holes the
fixes opened, and what closed them):**

12. A history rewrite chosen at Q1 changes every sha, so a scan run before it signs off a sha that
    is never pushed. Fixed: the rewrite is Task 9 Step 1, after the merge and before the liveness
    pair and the scan.
13. A rewrite with open worktrees leaves branches pointing at the old, unredacted history, and a
    later merge of one of them would bring every removed line back. Fixed: Step 0 merges every
    branch first and Step 1 recreates or deletes the rest.
14. The first draft's Q1 recommended publishing because "the plans pass the scan"; the scan cannot
    see counts or times in prose. Fixed: Q1a shows the pointers and says what the scan cannot see;
    Task 9 Step 4 lost its "may keep the figures" exception.
15. The tree's own `.bitranox/.gitignore` is untracked and ignores itself, so a clone would not
    ignore `.bitranox/` at all, and the scan's deny-list lives there. Fixed: decision 5 adds
    `.bitranox/` to the tracked `.gitignore`, and Task 1 Step 5 proves it in a clone.
16. The liveness pair accepted exit 1 alone; a scan that crashes on import also exits 1 from
    Python. Fixed: the scan maps its own failures to 2, and the pair requires the named hits.
17. The `bitranox-skills` clone holds an untracked leftover mirror directory of the sibling
    project; a directory-wide `git add` there would publish it. Fixed: Task 14 commits by path and
    checks `git status` first.
18. The notebook would have been "fixed" to add `src` to `sys.path`, which no `!` subprocess sees,
    and verified with a local `nbconvert` whose working directory (the notebook's folder) differs
    from CI's (the repo root). Fixed: decision 17's bootstrap finds the checkout from any
    directory, and Task 5 runs the workflow's own snippet from the repo root.


**Third adversarial pass (after the re-review in `.bitranox/sdd/plans-rereview.md`; new holes the
fixes opened, and what closed them):**

19. Replacing the main checkout's refs after a rewrite leaves the old history reachable through
    any branch, tag, remote-tracking ref (the private Gitea remote added for the backup), reflog
    or other worktree HEAD, and `rev-list --all` then shows the scan every removed line again.
    Fixed: Task 9 Step 1's sub-steps delete those refs from a written list, remove the Gitea
    remote, expire reflogs, and assert the ref and commit sets equal the rewritten clone's.
20. The shared stash is one of those refs and holds other sessions' work, so a blanket delete
    could destroy it. Fixed: a non-empty stash is a STOP, never dropped.
21. A mirror scan over the skill directory missed the other files the pushed commit changes, and
    a liveness pair on planted test terms proved nothing about the real terms file. Fixed: `--diff`
    over the pushed commit's added lines, and a liveness pair in the same mode with the real terms
    file; an empty terms file is exit 2, never clean.
22. `make release` can leave a regenerated `Makefile` behind; reading that as "the release made a
    commit" would stop a good release, and ignoring every change would miss a real one. Fixed:
    Task 13 asserts `main` and the tag's sha, and allows only the `Makefile` in the working tree.
23. A pointer list of line numbers rots with every edit, and the second fix round moved the M3
    lines again. Fixed: the pointers name the commit they are counted in, and Q1a re-greps the
    tracked plans for any further description of the private monitoring at the time it is asked.

**Fourth adversarial pass (after the re-review in `.bitranox/sdd/plans-rereview-2.md`; new holes
the fixes opened, and what closed them):**

24. The pointer list searched the plans only, while the rule binds every tracked file; a grep of
    the whole tree for the same phrasing found one line in `tests/fixtures/README.md`, which Q1a
    (a question about `docs/plans/`) would never have shown. Fixed: it is listed under Inputs and
    reworded by Task 1 Step 3 whatever Q1a decides.
25. Untracking a path in Task 1 is what keeps Task 9's `reset --hard` from deleting it, but a path
    the rewrite drops that was NOT untracked (a Q1b choice applied late, a new plan committed
    after Task 1) would still be deleted silently. Fixed: sub-step 3 asserts the deletion diff
    between the two tips is empty before the reset, and stops otherwise.
26. Deleting refs is safe only if every one of them is reachable elsewhere; the backup push had no
    stated form, so "pushed to Gitea" could have meant `main` only. Fixed: the push is `--all`
    plus `--tags`, and sub-step 2 checks each ref against `main` or the remote before deleting it.

## Review findings not taken, and why

- **I12, in part (the redactor importing the scan's patterns).** The review proposed one pattern
  module that the scan, the redactor and the fixture guard all import. The scan and the fixture
  guard are verifiers and share the module (decision 7); the redactor is the fixer and keeps its
  own patterns. A verifier that shares the fixer's list can only confirm the fixer ran, which is
  this plan's own riskiest assumption 2 and the reason the first draft's scan was widened; a
  shared module would re-create exactly that. The review's underlying concern (the scan's patterns
  must not come from `tests/`, and a failure to import must not read as hits) is taken in full:
  the patterns live under `scripts/`, the scan maps its own failures to exit 2, and a test proves
  the scan finds every value the redactor replaces, so the verifier is at least as wide as the
  fixer rather than identical to it. The redactor is also run as a plain script from
  `tests/fixtures/`, where `scripts/` is not on `sys.path`, so importing from there would need a
  path hack in a file that only ever runs by hand.
