# Daily Wi-Fi Report Mail (milestone M3 of backlog [31]) Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

Mode: quality

**Goal:** Once a day, `serve` mails a report of the last seven complete days of Wi-Fi samples, with
signal graphs, a grid of hours, channel lanes and access point names, and `wifi report` prints the
same report for any stored days.

**Architecture:** The domain folds stored samples, streamed one at a time, into frozen records, and
renders them as plain text; an adapter draws the same records as HTML tables kept under a byte
limit. An application module builds the report between a pass and its delivery, outside the state
lock, from the read-only SQLite store and a bounded name lookup on the host's own network. One new
`state.json` field records the last day settled, compared and marked as clock reports are.

**Tech Stack:** Python 3.15, stdlib `sqlite3`, `socket`, `threading`, `html`, pydantic v2 at the
edges, rich-click, pytest (doctests included), pyright strict, ruff, import-linter, bmk.

## Frozen inputs

- Spec: `docs/plans/2026-12-05-wifi-sampler-design.md` as commit `8eb6ffe` holds it. Its section 17
  wins over section 9.3 for the HTML. Sections 7, 9, 10, 11, 12, 15 and 16 apply.
- The M3 outline in `docs/plans/2026-12-18-wifi-sampler.md` at the same commit: its rules for the
  delivery record and its list of tests hold.
- Base of every task: `8eb6ffe`, which is `441165f` (release 0.4.6) plus the design amendment.
- The owner approved the look on a mock-up. It is not in the repository; the pages `mail-preview`
  writes after Task 11 replace it as the reference.

## Where the design did not hold

1. **`report_days` equal to `retention_days` is one day too many.** The design allows
   `report_days <= retention_days`. Retention deletes samples older than now minus
   `retention_days` x 24 h. The report of 07:00 starts at a midnight `report_days` days back, which
   is about 7 h older, so the oldest day would have lost its first hours. Built: refused unless
   `report_days < retention_days`, and only while sampling is on. **Consequence:** a site with
   sampling on and `retention_days` of 7 or less is refused (exit 78) after the upgrade until it
   sets `report_days` lower. The changelog says so.
2. **White marks on the mock-up's green fail 4.5:1** (measured 4.41). Built: black (4.76).
3. **The store's SQLite 3.30 floor has another reason than the one written down.** Design 7.1, the
   code and the error text name window functions and `FILTER`. No query uses either, and none in
   this plan does. The floor stays; the false reason goes out of the code (Task 3).
4. **`wifi report` does not stream day by day** (design section 11). It holds the report, which is
   bounded by 365 days x speakers x 25 cells, and prints it whole, because the table at the end
   needs its column widths. The samples are streamed.
5. **"As much as fits" is part of the page.** Eight speakers over seven days stay under the limit in
   every case tried, but not always with every chart: see "Page size" below.

## Global Constraints

Each floor names what sets it.

- Python floor 3.15: `requires-python` and ruff's `target-version` in `pyproject.toml`.
- SQLite floor 3.30: design section 7.1; the store's open refuses an older library.
- The gate is `make test` (bmk): ruff format and check over the whole tree, Markdown included,
  import-linter, pyright strict, pytest with `--doctest-modules`, coverage `fail_under = 80`. It
  reads the git index, so stage a task's files first. It may raise dependency floors: run
  `git -C "$WT" checkout -- pyproject.toml uv.lock` before each commit when it did.
- `FBT`, `PLR2004`, `S`, `TCH` and `PLR0913` (at most 5 parameters) are active in `src`. No
  suppression, no rule switched off.
- Layers: the domain imports no adapter and no `html`; markup is written in
  `adapters/notifiers` only. Doubles live in `adapters/memory`.
- Tests patch nothing of our own code. The clock, the network and the files are passed in.
- The HTML page is at most 80,000 bytes, all ASCII, tables with background colours and inline
  styles: no image, no script, no SVG. Text reaches 4.5:1 on its background, light and dark.
- Public repository: no private name, address or path. Speakers are `Speaker 1`, `Speaker A`;
  addresses 192.0.2.0/24; radio addresses `00:00:5e:00:53:xx`; hosts `ap-hall.example`.
- CI runs `ubuntu-latest` only (`[tool.ci] os`). Tests that start programs or read `/proc` are
  marked `os_linux`.
- No attribution line in a commit message. `.github/` is never touched.

**Paths used in the commands.** Set them in every shell:

```bash
WT=/absolute/path/of/your/worktree
SCR=/absolute/path/of/an/empty/scratch/dir
MA=$(ls -d ~/.claude/plugins/cache/bitranox-skills/bitranox/*/skills/compuse-toolbox/scripts/mutation_arm.py | sort -V | tail -1)
cd "$WT"
```

**How the code blocks are applied.** `Create` means: write the block as that file, whole. `Patch`
means: save the block to a file and run `git -C "$WT" apply FILE`. Every block was cut from a commit
that passed the checks of its task (see "Build and replay record"). A patch that does not apply is a
STOP condition, not something to adapt.

## What was measured

| What                                                                                    | Result                                                                          |
|-----------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|
| Page, 8 speakers x 7 days, share of hours in trouble 2 / 5 / 10 / 12 %                  | 66,313 / 77,734 / 77,929 / 79,898 bytes, charts for all 8                       |
| The same at 15 / 25 / 100 %                                                             | 75,302 / 72,042 / 69,184 bytes, charts for 7 / 6 / 4, a short card for the rest |
| Page, 8 speakers x 14 days, 2 / 10 / 100 %                                              | 79,518 / 73,621 / 76,049 bytes, charts for 7 / 5 / 3                            |
| `mail-preview`: usual week of 3 speakers, worst week of 8, report under alerts          | 30,152 / 74,342 / 33,841 bytes                                                  |
| Peak memory of a child building and rendering, 8 speakers, 1 / 7 / 14 days, 3 runs each | 74.3 to 74.4 / 74.9 to 75.6 / 76.4 MB                                           |
| CPU time to read and fold 14 days of 8 speakers, 60 s samples, one efficiency core      | 2.99 to 3.24 s (median 3.12); 1.40 to 2.98 s on any core                        |
| The same with 30 s samples, the shortest interval allowed                               | 5.79 to 6.41 s (median 5.89); 4.13 to 5.83 s on any core                        |
| Lookup of an unknown radio in a real /24                                                | 1.01 s                                                                          |

**Page size.** Google publishes no limit. A test series of an email testing company found the cut
"around 102KB" of HTML, not always at the same size, and advises to stay below about 80 KB
(<https://www.emailonacid.com/blog/article/email-development/gmail-email-clipping>). Another one
measured cuts at 99,507 to 100,217 bytes, counted before the mail service filters the markup, style
tags included (<https://github.com/hteumeuleu/email-bugs/issues/41>). Images and attachments do
not count. Whether the plain text part counts is not known: no source says so.

**Sandbox.** With every sandbox line of the unit `install-service` writes, except the state
directory, a transient unit run as `nobody` read `/proc/net/arp` and `/proc/net/route`, made three
new neighbours appear with three datagrams, and got four of four names from the name service. Two
controls failed as they had to (a write to `/proc/sys`, and the same probe with a private network).
This was a container under systemd 259, not one of the sites: Task 14 checks it there.

## Decisions (autonomous)

Each was taken while planning, with its reason. MEASURED means a run settled it.

1. **Where the report is built:** in `serve`'s loop between a pass and its delivery, before the
   message floor, outside the state lock. A read of 25 s and a lookup of 5 s would hold the lock
   against every command. Any completed pass can carry it.
2. **Its time counts:** 30 s are added to the pass's delivery extension and to the check that a pass
   and its delivery fit in `site_pass_s`, while sampling is on. A site with very short intervals may
   be refused; the message names the keys. MEASURED: 14 days of 8 speakers sampled every 60 s take
   2.99 to 3.24 CPU seconds on one efficiency core, 1.40 to 2.98 unpinned, so 25 s allow a host about
   8 times slower than that core. At 30 s, the shortest interval allowed, they take 5.79 to 6.41 and
   4.13 to 5.83, which leaves about 4 times. No small board was measured.
3. **A read that fails or is too slow** leaves the report owed and logs one warning per day and
   reason. A missing database is not a failure: the report then says `NO SAMPLES`.
4. **Nobody carries the part:** nothing is built, owed or recorded.
5. **The record is a day,** `wifi_reported_day`, compared and marked. No record: the latest due day
   is recorded and nothing sent. A record ahead of that day (the clock ran ahead): the same.
6. **Delivered, but the record could not be written:** remembered in memory, recorded by the next
   pass, not sent twice.
7. **When it is due** is compared as a moment, not as a wall time, so the day an hour repeats has one
   due time.
8. **The read is one query per speaker** over all days, not one per day (design 11 says per day):
   the primary key gives time order without a sort, and one row is held. It starts one interval
   early, to know the radio and the transmit counter before the first midnight. The database is
   closed before the name lookup, so the sampler's log can be folded back.
9. **A speaker without a sample in the window** is left out; one with none yesterday stays, badge
   `NO SAMPLES`.
10. **One block, not three.** The outline names `Table`, `Timeline` and `Legend` blocks. The report
    itself is the block; each renderer draws it. Section 17 made the two outputs too different to
    share smaller blocks.
11. **Medians** come from counts per dBm; for an even count the weaker middle is taken.
12. **Hours** are 3600 s from local midnight, 23 to 25 of them. The HTML folds them by clock hour
    into 24 columns.
13. **Two event models,** as the design asks: the text joins hits at most 5 minutes apart, the HTML
    10. The first eight of a day are kept and all are counted. The HTML makes one line of three or
    more changes of access point, and says "as above" for a login error it told already.
14. **At most 48 stretches** of one radio are kept per speaker; past that, the hourly cells give them,
    then coarser buckets. 48 is one change per 3.5 h over a week; the lanes are 600 px wide, so
    more would be thinner than a line.
15. **At most six lanes** per speaker, then "N more radios". Six link colours, none of them a signal
    colour; a seventh radio starts again at the first. The words always name the channel.
16. **Page limit 80,000 bytes,** kept by steps: fewer events per day, coarser lanes, then short cards
    from the healthiest speaker up, then a line saying how many are left out. The summary and the
    legend always stay.
17. **The access point rule is INFERRED from one site:** the owner is the neighbour whose LAN address
    equals the radio's but for the last byte and stands 0 to 2 below it, the nearest one. There, LAN
    addresses ending 1a and 1d own the radios 1c, and 1e and 1f. Two equally near: no name.
18. **The lookup** runs on a thread of its own, given up after 5 s; what it found by then counts. It
    reads the neighbour table, and only if a radio has no owner sends one datagram to each address
    of the speakers' network (a /24 at most), waits 1 s and reads once more. IPv4 only. It is
    skipped when every radio is named by hand or `access_point_dns` is off.
19. **`wifi report`:** `--since` and `--days` together are refused; today is refused; 365 days at
    most; a time cuts the first day at its full hour, because a cell is an hour. The default is the
    setting `report_days` (7 as shipped), not a fixed 7. No read limit: a person is waiting.
20. **It must run as the service user:** a state file another user owns is refused (78). Root would
    leave root-owned files beside the database.
21. **ntfy has its own switch class,** so a partly written `[watchdog.messages.ntfy]` table does not
    switch the report on there.
22. **The page keeps its 600 px frame** (the mock-up had 640), because every other mail uses it.
23. **The report has its own limit, one a day,** which `wifi_reported_day` already keeps, so it needs
    no floor and no further state field. It passes a shut message floor; what else is due goes with
    it and that message restarts the floor, the report alone does not. A notifier that refuses it is
    sent the rest of its message without the report in the same pass, and the report is tried again at
    most once per `min_interval_s` (`application/wifi_report_retry.py`); so is one that could not be built. Both waits are in memory
    alone, a restart tries once more at once. Built as a commit of its own
    after Task 13: the code of Tasks 8, 9 and 13 below still shows the report behind the message
    floor, and that commit replaces it.
24. **The plan's own code was built and replayed by its author** in place of a dispatched run
    (Self-Review item 9 allows it); the record is at the end.
25. **Fix round after the final review;** where it departs from the code of the tasks above, the code
    is right. A record is put back only when it lies after yesterday (replaces the second half of
    decision 5). A report that reached some recipients is settled, alone among the parts. A badge
    `NO ANSWER` from 15 silent minutes a day, ranked after the dropouts. The time on each radio is
    counted beside the stretches of decision 14, and the radios past the sixth lane of decision 15
    are named with their share. Signal and column legend in the plain text. The subject follows the
    page's order, in minutes.
26. **Second fix round, after four dedicated reviews;** the code is right where it departs from the
    tasks above. Time without a known radio counts for none, in lanes and shares, and a share is one
    of the whole window (design 17.2, item 4). The report names its day and never says "yesterday".
    A damaged sample is a refusal of the store, and the store's refusals are one tuple,
    `WIFI_STORE_REFUSALS`. The radios past the twelfth are `others` in `--json`, which names what
    counts samples `..._samples`, and they are never looked up. A day without Wi-Fi has that mark in
    the summary line.
27. **Third fix round;** the code is right where it departs from the tasks above. What is not known
    is told as that, from 15 minutes a day on, and a day mostly unknown is never `OK` (design 17.5).
    Minutes and expected counts follow the interval the samples were taken at, read off their gaps
    (`domain/wifi_pace.py`, design 17.3); chosen over a stored interval, which needs a schema change,
    and over a second pass. A speaker that answers while on no network is a state of its own, letter
    `W`. A login error is "as above" only when the page shows it above.
28. **Fourth fix round;** the code is right where it departs from the tasks above. An `unusable` sample
    is a state of its own, letter `F`, "check failed": the store cannot say whether ssh got in, and
    telling it apart further needs a schema change. The report reads 12 hours before its days and 3
    after them, for the interval alone; chosen over a longer look-ahead inside the days, which would
    not see a change late in the last one. Samples a second reading would settle stay as design 17.3
    lists them. The words beside a badge follow the badge, and the channel note names the reasons of
    that speaker (design 17.2, 17.5).
29. **Fix round after the full review;** the code is right where it departs from the tasks above. The
    report costs no alert (decision 23): not when anything goes wrong while it is built or put into a
    message, and not when a notifier refuses it. `wifi report --json` names an hour's state with words
    of its own, `not_on_wifi` and not the words of the page, so the page can be reworded without
    breaking a reader. A device id that stands in for a missing name is cleaned like a name. `knock`
    takes its port, so its test needs neither root nor a skip.
30. **Second fix round after the full review;** the code is right where it departs from the tasks
    above. The rest of a refused message goes out in the same pass, in what the first send left of
    that notifier's own budget, so neither the pass deadline nor the stop time grows. It passes a shut
    message floor as the refused message did, and restarts that floor once taken. No second send
    follows a send that may have arrived: chosen over telling the alert twice (decision 23). The
    look-up of access points sends one byte to each address. Switching sampling on makes the longest
    stop 30 s longer and the least `site_pass_s` 30 s higher, and every page that states either says so.

## What each required behaviour gets when the world differs

Verdicts: HANDLED (test), REFUSED (visible), ASSUMED (who confirms).

| Behaviour              | Variant                                                           | Verdict                                                                                                             |
|------------------------|-------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------|
| Names of access points | another maker numbers its radios another way                      | ASSUMED: the rule fits; confirmed per site by Task 14; if false, the report shows `..1f`, and a hand entry names it |
| Names of access points | the service user cannot read the table or send                    | ASSUMED from the sandbox run; Task 14 confirms; the short form shows                                                |
| HTML look              | a mail program drops omitted end tags or `bgcolor`                | ASSUMED: seen in Chrome only; the owner confirms in Task 14                                                         |
| One report a day       | first pass with sampling on, at 06:00 and at 09:00                | HANDLED, `test_serve_wifi_report.py`                                                                                |
| One report a day       | two days off, clock ahead, clock set back an hour                 | HANDLED, `test_wifi_report_due.py`                                                                                  |
| One report a day       | sampling switched on again after weeks                            | HANDLED: one report at once, which may say `NO SAMPLES`                                                             |
| One report a day       | delivered, then the state could not be written                    | HANDLED, `test_wifi_report_build.py`                                                                                |
| One report a day       | a message went out shortly before                                 | HANDLED: the report does not wait, `test_serve_wifi_report.py`                                                      |
| Delivery               | a notifier refuses the message because of the report              | HANDLED: it is sent the rest in the same pass; the report stays owed                                                |
| Delivery               | such a send used its whole budget, or may have arrived            | HANDLED: its next message goes without the report; an alert another took comes with a reminder                      |
| Read                   | database locked, damaged, newer                                   | REFUSED: one warning a day, tried once per `min_interval_s`; `wifi report` exits 2                                  |
| Read                   | no database, no sample                                            | HANDLED: the report says so                                                                                         |
| Read                   | too slow                                                          | REFUSED: one warning a day, tried once per `min_interval_s`                                                         |
| Hour cell              | one sample in the hour                                            | HANDLED: it decides the cell; the text shows samples of expected                                                    |
| Hour cell              | the login worked, the radio is on no network                      | HANDLED: a state of its own, fold, text and HTML tests                                                              |
| Hour cell              | the login worked, no signal was named                             | HANDLED: known time; `SIGNAL UNKNOWN` when no sample of the day has one                                             |
| Day                    | little or nothing known of it                                     | HANDLED: badge, summary, subject and headline say so, text and HTML tests                                           |
| Interval               | set to another value since, or on that day                        | HANDLED: read off the samples, `test_wifi_pace.py`                                                                  |
| Hour cell              | the check failed: `iw`, no ssh program, answer over the cap       | HANDLED: a state of its own, never a failed login; fold, text, HTML and JSON tests                                  |
| Interval               | changed shortly before the days, or late in the last one          | HANDLED: samples around the days are read, `test_wifi_pace.py`                                                      |
| Interval               | changed within the first 6 gaps ever, or twice within 12          | ASSUMED rare, nobody has measured it: some minutes are told as without samples                                      |
| Interval               | the sampler misses every second round for 12 rounds or more       | ASSUMED rare, nobody has measured it: such a stretch reads as sampled half as often                                 |
| Channel note           | several reasons on one speaker, or a gap the radio before keeps   | HANDLED: only the reasons of time on no channel, `test_html_wifi.py`                                                |
| Day                    | 23 or 25 hours                                                    | HANDLED, fold, text and HTML tests                                                                                  |
| Samples                | counter reset, change across a gap, a radio changing every minute | HANDLED, fold tests                                                                                                 |
| Names of speakers      | control characters, markup, 90 characters                         | HANDLED, text and HTML tests                                                                                        |
| Name service           | hangs, answers with an address or odd characters                  | HANDLED: 5 s, letters and digits only                                                                               |
| Page                   | more than fits                                                    | HANDLED: steps of decision 16, said on the page                                                                     |
| Zone                   | none set, container in UTC                                        | HANDLED: the host's zone; the settings' comment names it                                                            |
| Two processes          | `wifi report` beside `serve`                                      | HANDLED: read-only, WAL                                                                                             |

---

<!-- fmt:off -->


### Task 1: Settings and switches of the report

The settings exist and are judged; nothing reads them yet.

**Files:**
- Modify: `src/soundtouch_watchdog/domain/message_part.py`
- Modify: `src/soundtouch_watchdog/domain/routing.py`
- Modify: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml`
- Modify: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml`
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py`
- Test: `tests/test_cli_self_check.py`
- Test: `tests/test_message_settings.py`
- Test: `tests/test_serve_loop.py`
- Test: `tests/test_wifi_settings.py`

**Skills:** bitranox:coding-python-layered-config

**Interfaces:**
- Consumes: `MessageSwitchSettings`, `WifiSettings`, `MessagePart`, `NotifierSwitches` as they are
- Produces:
  - `MessagePart.WIFI_REPORT`; `NotifierSwitches(..., wifi_on: bool = True)`
  - `WifiSettings.report_at: str`, `.report_days: int`, `.good_dbm`, `.fair_dbm`, `.weak_dbm: int`, `.access_point_dns: bool`, `.access_points: dict[str, str]` (keys in lower case with colons)
  - `NtfyMessageSwitchSettings`, whose `wifi_report` is `False`

**Out of scope** - do NOT touch, though they look related:
- `CONFIG.md` - Task 13 writes all documentation once the behaviour is final.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- another setting than `alerts.timezone` names the zone reports use.

- [ ] **Step 1: Write the tests**

Patch `tests/test_cli_self_check.py`:

```diff
diff --git a/tests/test_cli_self_check.py b/tests/test_cli_self_check.py
index e325d16..35627e7 100644
--- a/tests/test_cli_self_check.py
+++ b/tests/test_cli_self_check.py
@@ -577,6 +577,7 @@ ALL_OFF: dict[str, bool] = dict.fromkeys(
         "failing_passes",
         "passes_complete_again",
         "repairs",
+        "wifi_report",
     ),
     False,
 )
```

Patch `tests/test_message_settings.py`:

```diff
diff --git a/tests/test_message_settings.py b/tests/test_message_settings.py
index f70f79f..d1632cd 100644
--- a/tests/test_message_settings.py
+++ b/tests/test_message_settings.py
@@ -17,11 +17,24 @@ def _refused(section: dict[str, object]) -> tuple[str, ...]:
     return rejection_problems(caught.value, section="watchdog")
 
 
-def test_every_switch_is_on_by_default() -> None:
+def test_every_switch_is_on_by_default_but_ntfys_wifi_report() -> None:
     routing = message_routing(WatchdogSettings(), notifiers=("email", "ntfy"))
-    # The clock repair is off by default, so its reports count for nothing yet.
-    off = NotifierSwitches(repair_on=False)
-    assert routing.by_notifier == {"email": off, "ntfy": off}
+    # The clock repair and the sampling are off by default, so their reports count for nothing yet.
+    email = NotifierSwitches(repair_on=False, wifi_on=False)
+    ntfy = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.WIFI_REPORT}, repair_on=False, wifi_on=False)
+    assert routing.by_notifier == {"email": email, "ntfy": ntfy}
+
+
+@pytest.mark.parametrize("section", [{}, {"alerts": True}], ids=["no-table", "a-table-without-the-key"])
+def test_ntfy_gets_the_wifi_report_only_when_its_own_key_says_so(section: dict[str, bool]) -> None:
+    # The shipped file is not the only source: a site's own ntfy table must not switch it on by leaving it out.
+    unsaid = WatchdogSettings.model_validate({"messages": {"ntfy": section}})
+    said = WatchdogSettings.model_validate({"messages": {"ntfy": {**section, "wifi_report": True}}})
+    carried = [
+        message_routing(settings, notifiers=("ntfy",)).by_notifier["ntfy"].carries(MessagePart.WIFI_REPORT)
+        for settings in (unsaid, said)
+    ]
+    assert carried == [False, True]
 
 
 def test_a_switch_turned_off_reaches_only_its_notifier() -> None:
@@ -33,8 +46,8 @@ def test_a_switch_turned_off_reaches_only_its_notifier() -> None:
 
 @pytest.mark.parametrize("part", list(MessagePart))
 def test_each_key_switches_its_own_part(part: MessagePart) -> None:
-    settings = WatchdogSettings.model_validate({"messages": {"ntfy": {part.value: False}}})
-    switches = message_routing(settings, notifiers=("ntfy",)).by_notifier["ntfy"]
+    settings = WatchdogSettings.model_validate({"messages": {"email": {part.value: False}}})
+    switches = message_routing(settings, notifiers=("email",)).by_notifier["email"]
     assert switches.parts == frozenset(MessagePart) - {part}
 
 
@@ -100,3 +113,16 @@ def test_a_notifier_with_the_seven_older_switches_off_is_silent_unless_a_repair_
     assert routing.by_notifier["ntfy"].silent is silent
     assert routing.sends_nothing is silent
     assert routing.heard_from() == (() if silent else ("ntfy",))
+
+
+@pytest.mark.parametrize(("enabled", "silent"), [(False, True), (True, False)], ids=["sampling-off", "sampling-on"])
+def test_the_wifi_report_switch_keeps_a_notifier_from_silence_only_while_sampling_is_on(
+    *, enabled: bool, silent: bool
+) -> None:
+    settings = WatchdogSettings.model_validate(
+        {"messages": {"email": {**SEVEN_OFF, "repairs": False}}, "wifi": {"enabled": enabled}}
+    )
+    routing = message_routing(settings, notifiers=("email",))
+    assert routing.by_notifier["email"].carries(MessagePart.WIFI_REPORT)
+    assert routing.by_notifier["email"].silent is silent
+    assert routing.sends_nothing is silent
```

Patch `tests/test_serve_loop.py`:

```diff
diff --git a/tests/test_serve_loop.py b/tests/test_serve_loop.py
index 75f4428..3ecd3d9 100644
--- a/tests/test_serve_loop.py
+++ b/tests/test_serve_loop.py
@@ -1354,6 +1354,7 @@ ALL_OFF: dict[str, object] = dict.fromkeys(
         "failing_passes",
         "passes_complete_again",
         "repairs",
+        "wifi_report",
     ),
     False,
 )
```

Patch `tests/test_wifi_settings.py`:

```diff
diff --git a/tests/test_wifi_settings.py b/tests/test_wifi_settings.py
index e9d7904..61639b5 100644
--- a/tests/test_wifi_settings.py
+++ b/tests/test_wifi_settings.py
@@ -36,7 +36,7 @@ REACHABILITY_FILE = (
     / "68-watchdog-reachability.toml"
 )
 #: The defaults as the design's section 10 states them, for the keys this release ships.
-DEFAULTS = {
+DEFAULTS: dict[str, object] = {
     "enabled": False,
     "exclude": (),
     "sample_interval_s": 60,
@@ -44,6 +44,13 @@ DEFAULTS = {
     "ssh_timeout_s": 30,
     "max_parallel": 8,
     "retention_days": 14,
+    "report_at": "07:00",
+    "report_days": 7,
+    "good_dbm": -65,
+    "fair_dbm": -70,
+    "weak_dbm": -76,
+    "access_point_dns": True,
+    "access_points": {},
 }
 #: Budgets small enough that a 30 s pass deadline outlasts one slow pass (five service calls, a
 #: speaker read and a stream probe: 20 s), so the deadline check is the only one that decides.
@@ -98,6 +105,10 @@ def test_the_shipped_reachability_file_carries_the_wifi_table_with_the_models_de
         ("max_parallel", 65),
         ("retention_days", 0),
         ("retention_days", 366),
+        ("report_days", 0),
+        ("report_days", 15),
+        ("good_dbm", 1),
+        ("weak_dbm", -111),
     ],
 )
 def test_a_wifi_value_out_of_range_is_refused_by_its_key(key: str, value: float) -> None:
@@ -117,6 +128,10 @@ def test_a_wifi_value_out_of_range_is_refused_by_its_key(key: str, value: float)
         {"max_parallel": 64},
         {"retention_days": 1},
         {"retention_days": 365},
+        {"report_days": 1},
+        {"report_days": 14},
+        {"good_dbm": 0},
+        {"weak_dbm": -110},
     ],
     ids=repr,
 )
@@ -274,3 +289,73 @@ def test_a_state_directory_ssh_would_misread_names_both_users_while_both_are_on(
 
 def test_a_state_directory_ssh_would_misread_loads_while_nothing_runs_ssh(tmp_path: Path) -> None:
     assert _settings(state=_state_ssh_misreads(tmp_path), wifi={"enabled": False}).state.directory.endswith("100%")
+
+
+# --- the daily report ---------------------------------------------------------------------------
+
+RADIO = "00:00:5e:00:53:1c"
+
+
+@pytest.mark.parametrize("at", ["24:00", "07:60", "7:00", "07:00\n", "0700", "", f"{chr(0x0660)}7:00"], ids=ascii)
+def test_a_report_time_that_is_no_time_of_day_is_refused(at: str) -> None:
+    problems = _problems(wifi={"report_at": at})
+    assert "wifi.report_at" in problems
+    assert 'must be a time of day as "HH:MM", 00:00 to 23:59' in problems
+
+
+@pytest.mark.parametrize("at", ["00:00", "19:59", "23:59"])
+def test_a_time_of_day_loads(at: str) -> None:
+    assert _wifi(report_at=at).report_at == at
+
+
+def test_a_report_as_long_as_the_retention_is_refused_while_sampling_is_on() -> None:
+    problems = _problems(wifi={**WIFI_ON, "report_days": 7, "retention_days": 7})
+    assert "report_days (7) must be below retention_days (7)" in problems
+
+
+def test_a_report_a_day_shorter_than_the_retention_loads() -> None:
+    assert _wifi(**WIFI_ON, report_days=7, retention_days=8).retention_days == 8
+
+
+def test_a_short_retention_loads_while_sampling_is_off() -> None:
+    # The shipped file always sets report_days, so a site that keeps two days and samples nothing must still start.
+    assert _wifi(retention_days=2).report_days == 7
+
+
+@pytest.mark.parametrize(
+    "levels",
+    [{"good_dbm": -70}, {"fair_dbm": -65}, {"fair_dbm": -76}, {"weak_dbm": -60}],
+    ids=["good-equals-fair", "fair-equals-good", "fair-equals-weak", "weak-above-both"],
+)
+def test_signal_levels_out_of_order_are_refused(levels: dict[str, int]) -> None:
+    assert "must fall in that order" in _problems(wifi=levels)
+
+
+def test_an_access_point_is_named_by_its_radio_address_in_any_spelling() -> None:
+    named = _wifi(access_points={"00-00-5E-00-53-1C": " hall ", "00:00:5e:00:53:1f": "attic"}).access_points
+    assert named == {RADIO: "hall", "00:00:5e:00:53:1f": "attic"}
+
+
+@pytest.mark.parametrize(
+    ("access_points", "problem"),
+    [
+        ({"00:00:5e:00:53": "hall"}, "entry 1: its key must be a radio address of six hex pairs"),
+        ({f"{RADIO}\n:": "hall"}, "entry 1: its key must be a radio address of six hex pairs"),
+        ({RADIO: "hall", "1c": "attic"}, "entry 2: its key must be a radio address of six hex pairs"),
+        ({RADIO: "hall", RADIO.upper(): "attic"}, "entry 2 names a radio address an entry before it names already"),
+        ({RADIO: "  "}, "entry 1: its name must have 1 to 32 characters"),
+        ({RADIO: "h" * 33}, "entry 1: its name must have 1 to 32 characters"),
+        ({RADIO: f"ha{chr(0x202E)}ll"}, "entry 1: its name must have 1 to 32 characters"),
+    ],
+    ids=["too-short", "newline", "second", "twice", "blank", "long", "bidi"],
+)
+def test_a_bad_access_point_entry_is_refused_by_its_position(access_points: dict[str, str], problem: str) -> None:
+    problems = _problems(wifi={"access_points": access_points})
+    assert "wifi.access_points" in problems
+    assert problem in problems
+
+
+def test_more_access_points_than_a_site_has_are_refused() -> None:
+    entries = {f"00:00:1e:00:{high:02x}:{low:02x}": "hall" for high in range(2) for low in range(256)}
+    assert "wifi.access_points" in _problems(wifi={"access_points": dict(list(entries.items())[:257])})
+    assert len(_wifi(access_points=dict(list(entries.items())[:256])).access_points) == 256
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_cli_self_check.py tests/test_message_settings.py tests/test_serve_loop.py tests/test_wifi_settings.py`

Expected (measured with the tests alone on the task before):

```text
FAILED tests/test_cli_self_check.py::test_a_notifier_failing_problem_names_its_notifier_and_no_other_problem_carries_the_key
FAILED tests/test_cli_self_check.py::test_a_notifier_with_every_switch_off_raises_no_notifier_failing_problem
FAILED tests/test_cli_self_check.py::test_every_message_switched_off_for_every_notifier_is_a_problem_and_exits_1[json]
FAILED tests/test_cli_self_check.py::test_every_message_switched_off_for_every_notifier_is_a_problem_and_exits_1[table]
FAILED tests/test_cli_self_check.py::test_one_switch_left_on_is_no_sends_nothing_problem
FAILED tests/test_cli_self_check.py::test_the_repairs_switch_alone_sends_something_only_while_the_clock_repair_is_on[clock-repair-dry-run]
... 42 more
48 failed, 288 passed
```

- [ ] **Step 3: Write the code**

Patch `src/soundtouch_watchdog/domain/message_part.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/message_part.py b/src/soundtouch_watchdog/domain/message_part.py
index 357f211..09c8c35 100644
--- a/src/soundtouch_watchdog/domain/message_part.py
+++ b/src/soundtouch_watchdog/domain/message_part.py
@@ -23,3 +23,4 @@ class MessagePart(StrEnum):
     FAILING_PASSES = "failing_passes"
     PASSES_COMPLETE_AGAIN = "passes_complete_again"
     REPAIRS = "repairs"
+    WIFI_REPORT = "wifi_report"
```

Patch `src/soundtouch_watchdog/domain/routing.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/routing.py b/src/soundtouch_watchdog/domain/routing.py
index b7250aa..033dccd 100644
--- a/src/soundtouch_watchdog/domain/routing.py
+++ b/src/soundtouch_watchdog/domain/routing.py
@@ -68,11 +68,14 @@ class NotifierSwitches:
             repair reports; while none is, the ``repairs`` switch alone does not keep this notifier
             from being silent (owner 2026-10-21). A report left from before the repair was switched
             off is still carried where the switch is on.
+        wifi_on: The Wi-Fi speakers are sampled, so there is a daily Wi-Fi report; while they are
+            not, the ``wifi_report`` switch alone does not keep this notifier from being silent.
     """
 
     parts: frozenset[MessagePart] = frozenset(MessagePart)
     muted_kinds: frozenset[FindingKind] = frozenset()
     repair_on: bool = True
+    wifi_on: bool = True
 
     def carries(self, part: MessagePart) -> bool:
         """Whether this notifier's switch for ``part`` is on."""
@@ -82,11 +85,13 @@ class NotifierSwitches:
         """Whether ``part`` can reach this notifier at all, by the rule that carries it.
 
         A recovery needs its alert and the recovered note needs the failing report, so neither
-        counts on its own; a repair report needs a repair switched on; every other part goes where
-        its switch is on.
+        counts on its own; a repair report needs a repair switched on and the Wi-Fi report needs
+        sampling switched on; every other part goes where its switch is on.
         """
         if part is MessagePart.REPAIRS:
             return self.repair_on and self.carries(part)
+        if part is MessagePart.WIFI_REPORT:
+            return self.wifi_on and self.carries(part)
         if part is MessagePart.ALERTS:
             return any(self.carries_alert(kind) for kind in FindingKind)
         if part is MessagePart.RECOVERIES:
```

Patch `src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml
index db47c99..1056b16 100644
--- a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml
+++ b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml
@@ -51,6 +51,13 @@ passes_complete_again = true
 # Type: boolean
 repairs = true
 
+# Purpose: The daily report on the Wi-Fi speakers' link (signal, dropouts, access points), owed
+#          from [watchdog.wifi] report_at. It stays owed until a notifier that carries it takes it.
+#          Nothing is owed while [watchdog.wifi] enabled is false, and then this switch alone does
+#          not count: a notifier with every other switch off is silent.
+# Type: boolean
+wifi_report = true
+
 # Purpose: Alert kinds this notifier never sends, nor their recoveries. notifier-failing is
 #          reported through the OTHER notifiers; muting it on the only working one silences it.
 # Type: list of finding kinds such as "unreachable", "clock-reset"; not unregistered or
@@ -58,7 +65,8 @@ repairs = true
 muted_kinds = []
 
 [watchdog.messages.ntfy]
-# The same switches for ntfy; see [watchdog.messages.email] above.
+# The same switches for ntfy; see [watchdog.messages.email] above. The daily Wi-Fi report is off
+# here: its text is far longer than a push message.
 start = true
 corrupt_state = true
 alerts = true
@@ -67,4 +75,5 @@ first_pass_summary = true
 failing_passes = true
 passes_complete_again = true
 repairs = true
+wifi_report = false
 muted_kinds = []
```

Patch `src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
index 53a7421..48d0efb 100644
--- a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
+++ b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
@@ -56,3 +56,34 @@ max_parallel = 8
 # Purpose: Days of samples kept
 # Type: integer, 1..365
 retention_days = 14
+
+# Purpose: Local time of day the daily Wi-Fi report is owed from (in [watchdog.alerts] timezone,
+#          else this host's zone: a container without TZ runs in UTC, so name the zone there). It
+#          goes out with the first message after it that the hourly floor lets through; which
+#          notifier gets it, [watchdog.messages.<notifier>] wifi_report says.
+# Type: string "HH:MM", 00:00 to 23:59
+report_at = "07:00"
+
+# Purpose: Complete local days the report covers, the last one yesterday
+# Type: integer, 1..14, below retention_days while enabled
+report_days = 7
+
+# Purpose: The weakest signal of each level, in dBm (closer to 0 is stronger); a weaker one than
+#          weak_dbm is "very weak"
+# Type: integers, -110..0, each below the one before it
+good_dbm = -65
+fair_dbm = -70
+weak_dbm = -76
+
+# Purpose: Look up the access points' names in the name service (DNS). The report finds the access
+#          point among this host's neighbours by its address, asks for the name of that address, and
+#          shows the end of the radio address when it finds none
+# Type: boolean
+access_point_dns = true
+
+# Purpose: Names given by hand, by radio address (BSSID, as "iw dev" prints it); a name here wins
+#          over the name service. One access point has one radio address per band
+# Type: table of "radio address" = "name", names of 1 to 32 characters; at most 256 entries. Set it
+#       in a TOML file (a variable's name cannot hold the address)
+[watchdog.wifi.access_points]
+# "00:00:5e:00:53:1c" = "hall"
```

Patch `src/soundtouch_watchdog/adapters/config/watchdog.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/config/watchdog.py b/src/soundtouch_watchdog/adapters/config/watchdog.py
index 62c6296..ab5ed58 100644
--- a/src/soundtouch_watchdog/adapters/config/watchdog.py
+++ b/src/soundtouch_watchdog/adapters/config/watchdog.py
@@ -399,6 +399,7 @@ class MessageSwitchSettings(BaseModel, frozen=True, extra="forbid"):
     failing_passes: bool = True
     passes_complete_again: bool = True
     repairs: bool = True
+    wifi_report: bool = True
     muted_kinds: tuple[FindingKind, ...] = ()
 
     @field_validator("muted_kinds")
@@ -410,13 +411,14 @@ class MessageSwitchSettings(BaseModel, frozen=True, extra="forbid"):
             raise ValueError(f"{', '.join(silent)} never alert, so there is nothing to mute")
         return value
 
-    def switches(self, *, repair_on: bool) -> NotifierSwitches:
+    def switches(self, *, repair_on: bool, wifi_on: bool) -> NotifierSwitches:
         """These settings as the domain's switches.
 
         Args:
             repair_on: A repair is switched on for any repairable kind (:attr:`RepairSettings.reports_clocks`
                 or :attr:`RepairSettings.repairs_accounts`), so the ``repairs`` switch counts toward
                 whether this notifier is silent.
+            wifi_on: The Wi-Fi speakers are sampled, so the ``wifi_report`` switch counts the same way.
         """
         on = {
             MessagePart.START: self.start,
@@ -427,19 +429,27 @@ class MessageSwitchSettings(BaseModel, frozen=True, extra="forbid"):
             MessagePart.FAILING_PASSES: self.failing_passes,
             MessagePart.PASSES_COMPLETE_AGAIN: self.passes_complete_again,
             MessagePart.REPAIRS: self.repairs,
+            MessagePart.WIFI_REPORT: self.wifi_report,
         }
         return NotifierSwitches(
             parts=frozenset(part for part, is_on in on.items() if is_on),
             muted_kinds=frozenset(self.muted_kinds),
             repair_on=repair_on,
+            wifi_on=wifi_on,
         )
 
 
+class NtfyMessageSwitchSettings(MessageSwitchSettings, frozen=True, extra="forbid"):
+    """ntfy's switches: as email's, but without the daily Wi-Fi report, which is too long for a phone's push."""
+
+    wifi_report: bool = False
+
+
 class MessagesSettings(BaseModel, frozen=True, extra="forbid"):
     """The message switches, one table per notifier."""
 
     email: MessageSwitchSettings = Field(default_factory=MessageSwitchSettings)
-    ntfy: MessageSwitchSettings = Field(default_factory=MessageSwitchSettings)
+    ntfy: NtfyMessageSwitchSettings = Field(default_factory=NtfyMessageSwitchSettings)
 
 
 class NtfySettings(BaseModel, frozen=True, extra="forbid", hide_input_in_errors=True):
@@ -580,6 +590,13 @@ class SshSettings(BaseModel, frozen=True, extra="forbid"):
         return value
 
 
+_TIME_OF_DAY = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
+_RADIO_ADDRESS = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")
+#: The longest access point name a report shows, and the most radios a site names.
+_ACCESS_POINT_NAME_MOST = 32
+_ACCESS_POINTS_MOST = 256
+
+
 class WifiSettings(BaseModel, frozen=True, extra="forbid"):
     """Whether ``serve`` samples the Wi-Fi speakers' link, and how: ``[watchdog.wifi]``.
 
@@ -594,11 +611,21 @@ class WifiSettings(BaseModel, frozen=True, extra="forbid"):
     or invisible formatting character, is refused by its position (its text may not print safely).
     The whole list is held, one string per entry, as the configuration writes it.
 
+    ``report_at`` and ``report_days`` say when the daily report is owed and how many complete local
+    days it covers. While sampling is on, ``report_days`` must be below ``retention_days``: retention
+    counts back from now and the report from the last midnight, so with the two equal the oldest day
+    would already have lost its first hours. ``good_dbm``, ``fair_dbm`` and ``weak_dbm`` are the
+    weakest reading of each level (a weaker one is "very weak"), refused unless they fall in that
+    order. ``access_points`` names an access point by its radio address (the BSSID, six hex pairs);
+    a name written there wins over the one from the name service, which ``access_point_dns`` turns off.
+
     Examples:
         >>> WifiSettings().enabled, WifiSettings().sample_interval_s
         (False, 60)
         >>> WifiSettings(exclude=(" Speaker 1 ",)).exclude
         ('Speaker 1',)
+        >>> WifiSettings(access_points={"00-00-5E-00-53-1C": "hall"}).access_points
+        {'00:00:5e:00:53:1c': 'hall'}
     """
 
     enabled: bool = False
@@ -608,6 +635,13 @@ class WifiSettings(BaseModel, frozen=True, extra="forbid"):
     ssh_timeout_s: int = Field(default=30, ge=5, le=120)
     max_parallel: int = Field(default=8, ge=1, le=64)
     retention_days: int = Field(default=14, ge=1, le=365)
+    report_at: str = "07:00"
+    report_days: int = Field(default=7, ge=1, le=14)
+    good_dbm: int = Field(default=-65, ge=-110, le=0)
+    fair_dbm: int = Field(default=-70, ge=-110, le=0)
+    weak_dbm: int = Field(default=-76, ge=-110, le=0)
+    access_point_dns: bool = True
+    access_points: dict[str, str] = Field(default_factory=dict, max_length=_ACCESS_POINTS_MOST)
 
     @field_validator("exclude")
     @classmethod
@@ -621,6 +655,32 @@ class WifiSettings(BaseModel, frozen=True, extra="forbid"):
                 raise ValueError(f"entry {position} holds a control character or an invisible formatting character")
         return cleaned
 
+    @field_validator("report_at")
+    @classmethod
+    def _a_time_of_day(cls, value: str) -> str:
+        if _TIME_OF_DAY.fullmatch(value) is None:
+            raise ValueError('must be a time of day as "HH:MM", 00:00 to 23:59')
+        return value
+
+    @field_validator("access_points")
+    @classmethod
+    def _named_radios(cls, value: dict[str, str]) -> dict[str, str]:
+        named: dict[str, str] = {}
+        for position, (address, name) in enumerate(value.items(), start=1):
+            # The position, never the text: a refused entry is what may not print safely.
+            radio, shown = address.strip().lower().replace("-", ":"), name.strip()
+            if _RADIO_ADDRESS.fullmatch(radio) is None:
+                raise ValueError(f"entry {position}: its key must be a radio address of six hex pairs")
+            if radio in named:
+                raise ValueError(f"entry {position} names a radio address an entry before it names already")
+            if not 1 <= len(shown) <= _ACCESS_POINT_NAME_MOST or any(is_control_character(c) for c in shown):
+                raise ValueError(
+                    f"entry {position}: its name must have 1 to {_ACCESS_POINT_NAME_MOST} characters, none of them "
+                    "a control or invisible formatting character"
+                )
+            named[radio] = shown
+        return named
+
     @field_validator("sample_interval_s")
     @classmethod
     def _divides_the_hour(cls, value: int) -> int:
@@ -637,6 +697,24 @@ class WifiSettings(BaseModel, frozen=True, extra="forbid"):
             )
         return self
 
+    @model_validator(mode="after")
+    def _levels_fall_in_order(self) -> WifiSettings:
+        if not self.good_dbm > self.fair_dbm > self.weak_dbm:
+            raise ValueError(
+                f"good_dbm ({self.good_dbm}), fair_dbm ({self.fair_dbm}) and weak_dbm ({self.weak_dbm}) must fall in "
+                "that order: each level's limit is weaker than the one before it"
+            )
+        return self
+
+    @model_validator(mode="after")
+    def _report_days_are_kept(self) -> WifiSettings:
+        if self.enabled and self.report_days >= self.retention_days:
+            raise ValueError(
+                f"report_days ({self.report_days}) must be below retention_days ({self.retention_days}): the report "
+                "counts whole days back from midnight, retention from now, so the oldest day would be cut"
+            )
+        return self
+
     @property
     def probe_s(self) -> float:
         """One speaker's worst case: the TCP connect's bound plus the ssh call's.
@@ -1829,13 +1907,16 @@ def message_routing(settings: WatchdogSettings, *, notifiers: Collection[str]) -
         >>> sorted(message_routing(WatchdogSettings(), notifiers=("email",)).by_notifier)
         ['email']
     """
-    tables = {"email": settings.messages.email, "ntfy": settings.messages.ntfy}
+    tables: dict[str, MessageSwitchSettings] = {"email": settings.messages.email, "ntfy": settings.messages.ntfy}
     unknown = [name for name in notifiers if name not in tables]
     if unknown:
         raise ValueError(f"no [watchdog.messages] table for notifier(s) {', '.join(unknown)}")
     # "Repairs on" means any repair kind is: either makes repair reports.
     on = settings.repair.reports_clocks or settings.repair.repairs_accounts or settings.repair.repairs_wedges
-    return MessageRouting(by_notifier={name: tables[name].switches(repair_on=on) for name in notifiers})
+    wifi_on = settings.wifi.enabled
+    return MessageRouting(
+        by_notifier={name: tables[name].switches(repair_on=on, wifi_on=wifi_on) for name in notifiers}
+    )
 
 
 def pass_config(settings: WatchdogSettings, *, notifiers: Collection[str]) -> PassConfig:
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_cli_self_check.py tests/test_message_settings.py tests/test_serve_loop.py tests/test_wifi_settings.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `337 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t1.json`:

```json
{
 "tests": [
  "tests/test_wifi_settings.py",
  "tests/test_message_settings.py"
 ],
 "arms": [
  {
   "label": "report days may equal retention",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "self.report_days >= self.retention_days",
   "new": "self.report_days > self.retention_days"
  },
  {
   "label": "report days judged with sampling off",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "if self.enabled and self.report_days",
   "new": "if self.report_days"
  },
  {
   "label": "levels in any order",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "if not self.good_dbm > self.fair_dbm > self.weak_dbm:",
   "new": "if not self.good_dbm > self.fair_dbm:"
  },
  {
   "label": "time of day unchecked",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "if _TIME_OF_DAY.fullmatch(value) is None:",
   "new": "if _TIME_OF_DAY.match(value) is None:"
  },
  {
   "label": "a radio named twice",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "            if radio in named:\n",
   "new": "            if False:\n"
  },
  {
   "label": "control characters in a name",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "not 1 <= len(shown) <= _ACCESS_POINT_NAME_MOST or any(is_control_character(c) for c in shown)",
   "new": "not 1 <= len(shown) <= _ACCESS_POINT_NAME_MOST"
  },
  {
   "label": "ntfy carries the report",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "    wifi_report: bool = False\n",
   "new": "    wifi_report: bool = True\n"
  },
  {
   "label": "report counts while sampling is off",
   "file": "src/soundtouch_watchdog/domain/routing.py",
   "old": "return self.wifi_on and self.carries(part)",
   "new": "return self.carries(part)"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t1.json" --python .venv/bin/python --timeout 120`

Expected: 8 of 8 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(config): settings and switches of the daily Wi-Fi report` as the one line of `$SCR/t1-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/message_part.py \
    src/soundtouch_watchdog/domain/routing.py \
    src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml \
    src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml \
    src/soundtouch_watchdog/adapters/config/watchdog.py \
    tests/test_cli_self_check.py \
    tests/test_message_settings.py \
    tests/test_serve_loop.py \
    tests/test_wifi_settings.py
git -C "$WT" commit -F "$SCR/t1-msg.txt"
```

### Task 2: Records of the report and the fold that fills them

Pure domain code. Memory: per speaker one previous sample, one open day (25 cells, counts per dBm, at most 8 events of each kind), the finished days and at most 48 stretches. It takes an iterable and never a list.

**Files:**
- Create: `src/soundtouch_watchdog/domain/wifi_fold.py`
- Create: `src/soundtouch_watchdog/domain/wifi_report.py`
- Test: `tests/test_wifi_fold.py` (new)
- Test: `tests/wifi_samples.py` (new)

**Skills:** none

**Interfaces:**
- Consumes: `SshOutcome`, `HOUR_S` from `domain/wifi.py`
- Produces:
  - `Reading`, `Link(bssid, freq_mhz)`, `HourState`, `HourCell`, `DayRow`, `Span`, `LinkChange`, `LinkShare`, `LinkRun`, `SignalLimits.level(dbm)`, `SpeakerReport`, `WifiReport`, `DayWindow(day, start, end)`
  - `day_windows(last: date, *, days: int, tz: tzinfo | None) -> tuple[DayWindow, ...]`; `coarser_runs(speaker, *, limit)`
  - `FoldRules(windows, interval_s, tz)`; `fold_speaker(device_id, readings, *, rules) -> SpeakerReport | None`; `ranked(speakers)`
  - `tests/wifi_samples.py`: made-up readings for every later test

**Out of scope** - do NOT touch, though they look related:
- `src/soundtouch_watchdog/domain/wifi.py` - the sampler's rules; the report reads what they stored.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- `SshOutcome` has other members than OK, LOST, HOSTKEY, REFUSED and UNUSABLE.

- [ ] **Step 1: Write the tests**

Create `tests/test_wifi_fold.py`:

```python
"""The fold from stored samples to the daily report's records."""

from __future__ import annotations

import tracemalloc
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest
from hypothesis import given
from hypothesis import strategies as st
from wifi_samples import (
    ATTIC_5,
    DAY,
    HALL_2,
    HALL_5,
    SPEAKER,
    at,
    folded,
    lost,
    reading,
    rules,
    silent,
)

from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_fold import RUNS_KEPT, fold_speaker, ranked
from soundtouch_watchdog.domain.wifi_report import (
    OTHER_LINKS,
    HourState,
    Link,
    LinkRun,
    LinkShare,
    Reading,
    SignalLevel,
    SignalLimits,
    by_clock_hour,
    coarser_runs,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

SPRING, AUTUMN = date(2026, 3, 29), date(2026, 10, 25)
DAY_BEFORE = DAY - timedelta(days=1)


# --- one hour, one state ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seen", "state"),
    [
        ([], HourState.NO_SAMPLES),
        ([reading(at("08:00"))], HourState.OK),
        ([reading(at("08:00")), reading(at("08:01"), outcome=SshOutcome.REFUSED, link=None)], HourState.NO_LOGIN),
        (
            [
                reading(at("08:00")),
                reading(at("08:01"), outcome=SshOutcome.REFUSED, link=None),
                reading(at("08:02"), link=ATTIC_5),
            ],
            HourState.CHANGED,
        ),
        ([reading(at("08:00")), reading(at("08:01"), link=ATTIC_5), silent(at("08:02"))], HourState.SILENT),
        ([silent(at("08:00")), lost(at("08:01")), reading(at("08:02"))], HourState.LOST),
    ],
    ids=["none", "ok", "no-login", "changed", "silent", "lost"],
)
def test_a_cell_shows_the_worst_thing_its_hour_held(seen: list[Reading], state: HourState) -> None:
    # The first sample of the day keeps the speaker in the report when the hour under test has none.
    cells = folded([reading(at("00:00")), *seen]).last_day.cells
    assert cells[8].state == state
    assert (cells[8].hour, cells[7].state, cells[9].state) == (8, HourState.NO_SAMPLES, HourState.NO_SAMPLES)


@pytest.mark.parametrize("outcome", [SshOutcome.HOSTKEY, SshOutcome.REFUSED, SshOutcome.UNUSABLE])
def test_a_login_that_failed_is_never_a_dropout(outcome: SshOutcome) -> None:
    day = folded([reading(at("08:00"), outcome=outcome, link=None, reachable=False, error="no route")]).last_day
    assert (day.lost, day.silent, day.no_login) == (0, 0, 1)
    assert (day.login_error, day.login_error_at) == ("no route", "08:00")


def test_the_days_first_login_error_is_kept_whole_and_safe() -> None:
    fix = "host key changed; run: ssh-keygen -R 192.0.2.21 " + "x" * 340
    seen = [
        reading(at("08:00"), outcome=SshOutcome.HOSTKEY, link=None, error=f"{fix}{chr(27)}"),
        reading(at("08:01"), outcome=SshOutcome.REFUSED, link=None, error="another"),
    ]
    assert folded(seen).last_day.login_error == fix


def test_a_login_error_without_text_names_its_kind() -> None:
    assert folded([reading(at("08:00"), outcome=SshOutcome.REFUSED, error=None)]).last_day.login_error == "refused"


# --- the signal ---------------------------------------------------------------------------------


@given(st.lists(st.integers(min_value=-110, max_value=0), min_size=1, max_size=60))
def test_the_median_is_the_weaker_middle_reading(signals: list[int]) -> None:
    seen = [reading(at("08:00") + 60 * i, signal_dbm=dbm) for i, dbm in enumerate(signals)]
    day = folded(seen).last_day
    ordered = sorted(signals)
    assert day.median_dbm == day.cells[8].median_dbm == ordered[(len(ordered) - 1) // 2]
    assert day.weakest_dbm == ordered[0]


def test_a_reading_out_of_range_counts_at_the_nearer_end() -> None:
    day = folded([reading(at("08:00"), signal_dbm=-4000), reading(at("09:00"), signal_dbm=12)]).last_day
    assert (day.weakest_dbm, day.cells[8].median_dbm, day.cells[9].median_dbm) == (-110, -110, 0)


def test_an_hour_without_a_reading_has_no_median() -> None:
    day = folded([lost(at("08:00"))]).last_day
    assert (day.median_dbm, day.weakest_dbm, day.cells[8].median_dbm, day.cells[8].link) == (None, None, None, None)


# --- days ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("day", "expected", "hours"),
    [
        (DAY, 1440, list(range(24))),
        (SPRING, 1380, [0, 1, *range(3, 24)]),
        (AUTUMN, 1500, [0, 1, 2, 2, *range(3, 24)]),
    ],
    ids=["plain", "clock-forward", "clock-back"],
)
def test_a_day_is_as_long_as_it_really_was(day: date, expected: int, hours: list[int]) -> None:
    row = folded([reading(at("23:59", day))], last=day).last_day
    assert (row.expected, [cell.hour for cell in row.cells]) == (expected, hours)
    assert row.cells[-1].state == HourState.OK


def test_the_two_runs_of_an_hour_the_clock_ran_through_twice_share_one_column() -> None:
    first = at("02:30", AUTUMN)
    seen = [reading(first, signal_dbm=-60), lost(first + 60), reading(first + 3600, signal_dbm=-72, link=ATTIC_5)]
    columns = by_clock_hour(folded(seen, last=AUTUMN).last_day.cells)
    twice = columns[2]
    assert twice is not None
    assert (len(columns), twice.state, twice.median_dbm, twice.link) == (24, HourState.LOST, -72, HALL_5)


def test_an_hour_the_clock_skipped_has_an_empty_column() -> None:
    columns = by_clock_hour(folded([reading(at("12:00", SPRING))], last=SPRING).last_day.cells)
    assert [hour for hour, cell in enumerate(columns) if cell is None] == [2]


def test_every_day_of_the_window_gets_a_row_and_midnight_starts_the_next() -> None:
    seen = [reading(at("23:59", DAY_BEFORE)), reading(at("00:00"))]
    days = folded(seen, days=3).days
    assert [(row.window.day.day, row.samples) for row in days] == [(2, 0), (3, 1), (4, 1)]


def test_samples_outside_the_window_are_not_counted() -> None:
    after = at("23:59") + 60
    assert folded([reading(at("00:00") - 60), reading(at("00:00")), reading(after)]).last_day.samples == 1
    assert fold_speaker(SPEAKER, [reading(at("00:00") - 60), reading(after)], rules=rules()) is None


def test_a_speaker_shows_its_latest_name_and_address() -> None:
    seen = [reading(at("08:00")), reading(at("09:00"), name=f"Speaker B{chr(27)}", ip="192.0.2.22")]
    report = folded(seen)
    assert (report.name, report.address) == ("Speaker B", "192.0.2.22")


def test_a_speaker_without_a_printable_name_shows_its_id() -> None:
    assert folded([reading(at("08:00"), name=chr(27))]).name == SPEAKER


# --- spans and spells ---------------------------------------------------------------------------


def test_hits_five_minutes_apart_are_one_dropout_and_six_minutes_apart_are_two() -> None:
    seen = [lost(at("08:00")), lost(at("08:05")), lost(at("08:11"))]
    day = folded(seen).last_day
    assert [(span.start, span.end, span.minutes, span.lost) for span in day.lost_spans] == [
        ("08:00", "08:05", 6, 2),
        ("08:11", "08:11", 1, 1),
    ]
    assert (day.lost, day.lost_span_count) == (3, 2)


def test_a_spell_joins_dropouts_and_silence_up_to_ten_minutes_apart() -> None:
    seen = [lost(at("08:00")), silent(at("08:10")), lost(at("08:21"))]
    day = folded(seen).last_day
    assert [(spell.start, spell.end, spell.lost, spell.silent) for spell in day.spells] == [
        ("08:00", "08:10", 1, 1),
        ("08:21", "08:21", 1, 0),
    ]
    assert [(span.start, span.silent) for span in day.silent_spans] == [("08:10", 1)]
    assert day.spell_count == 2


def test_hits_in_consecutive_samples_join_whatever_the_interval() -> None:
    seen = [lost(at("08:00")), lost(at("09:00")), lost(at("11:00"))]
    day = folded(seen, interval_s=3600).last_day
    assert [(span.start, span.end, span.minutes) for span in day.lost_spans] == [
        ("08:00", "09:00", 120),
        ("11:00", "11:00", 60),
    ]


def test_the_first_eight_events_of_a_day_are_kept_and_the_rest_counted() -> None:
    seen: list[Reading] = []
    for hour in range(10):
        link = HALL_2 if hour % 2 else HALL_5
        seen += [
            lost(at(f"{hour:02d}:00")),
            silent(at(f"{hour:02d}:20")),
            reading(at(f"{hour:02d}:40"), link=link),
        ]
    day = folded(seen).last_day
    kept = (day.lost_spans, day.silent_spans, day.spells, day.changes)
    assert [len(events) for events in kept] == [8, 8, 8, 8]
    assert (day.lost_span_count, day.silent_span_count, day.spell_count) == (10, 10, 20)
    assert day.lost_spans[-1].start == "07:00"


# --- the radio ----------------------------------------------------------------------------------


def test_a_change_of_channel_or_access_point_is_seen_across_a_dropout_and_midnight() -> None:
    seen = [
        reading(at("23:58", DAY_BEFORE), link=HALL_5),
        lost(at("23:59", DAY_BEFORE)),
        reading(at("00:00"), link=ATTIC_5),
        reading(at("00:01"), link=HALL_2),
        reading(at("00:02"), link=HALL_2),
    ]
    before, day = folded(seen, days=2).days
    assert (before.change_count, before.last_change_at) == (0, "")
    assert [(change.at, change.before, change.after) for change in day.changes] == [
        ("00:00", HALL_5, ATTIC_5),
        ("00:01", ATTIC_5, HALL_2),
    ]
    assert (day.change_count, day.last_change_at) == (2, "00:01")
    assert day.links == (LinkShare(link=HALL_2, samples=2), LinkShare(link=ATTIC_5, samples=1))


def test_the_sample_before_the_window_tells_the_first_change() -> None:
    day = folded([reading(at("00:00") - 60, link=HALL_2), reading(at("00:00"), link=HALL_5)]).last_day
    assert [(change.at, change.before) for change in day.changes] == [("00:00", HALL_2)]
    assert day.cells[0].state == HourState.CHANGED


def test_failed_transmits_add_up_across_resets_from_the_sample_before_the_window() -> None:
    counts = [100, 130, None, 140, 5, 7]
    seen = [reading(at("00:00") + 60 * (i - 1), tx_failed=count) for i, count in enumerate(counts)]
    day = folded(seen).last_day
    assert (day.tx_failed, day.resets) == (30 + 10 + 5 + 2, 1)


def test_the_first_counter_ever_seen_adds_nothing() -> None:
    assert folded([reading(at("08:00"), tx_failed=5000)]).last_day.tx_failed == 0


def test_radios_past_the_twelfth_count_as_others() -> None:
    links = [Link(f"00:00:5e:00:53:{i:02x}", 5300) for i in range(15)]
    seen = [reading(at("08:00") + 60 * i, link=link) for i, link in enumerate(links)]
    day = folded(seen).last_day
    assert len(day.links) == 13
    assert day.links[0] == LinkShare(link=OTHER_LINKS, samples=3)
    assert day.change_count == 12


# --- the lanes ----------------------------------------------------------------------------------


def test_the_runs_cover_the_window_and_hold_a_radio_through_a_short_gap() -> None:
    seen = [
        reading(at("06:00"), link=HALL_5),
        reading(at("06:11"), link=HALL_5),
        reading(at("06:22"), link=HALL_2),
        reading(at("06:34"), link=HALL_2),
    ]
    runs = folded(seen).runs
    assert runs == (
        LinkRun(None, 6 * 3600),
        LinkRun(HALL_5, 22 * 60),
        LinkRun(HALL_2, 60),
        LinkRun(None, 11 * 60),
        LinkRun(HALL_2, 60),
        LinkRun(None, 24 * 3600 - 6 * 3600 - 35 * 60),
    )


def _hopping(hops: int, *, every_s: int) -> Iterator[Reading]:
    for hop in range(hops):
        yield reading(at("00:00") + hop * every_s, link=HALL_2 if hop % 2 else HALL_5)


def test_as_many_runs_as_the_cap_are_kept_and_one_more_is_drawn_hour_by_hour() -> None:
    # The rest of the day after the last sample is one run more.
    kept = folded(_hopping(RUNS_KEPT - 1, every_s=600))
    coarse = folded(_hopping(RUNS_KEPT, every_s=600))
    assert (len(kept.runs), kept.runs[0]) == (RUNS_KEPT, LinkRun(HALL_5, 600))
    assert all(run.seconds % 3600 == 0 for run in coarse.runs)
    assert sum(run.seconds for run in kept.runs) == sum(run.seconds for run in coarse.runs) == 24 * 3600


def test_lanes_get_coarser_only_as_far_as_the_limit_asks() -> None:
    # Forty minutes of each hour on its own radio, the rest on the other one: 25 runs, 24 when drawn
    # by the hour, and one by two hours, where the two tie and the radio used first is shown.
    tens = [(hour, ten) for hour in range(24) for ten in range(6)]
    report = folded(
        reading(at(f"{hour:02d}:{ten}0"), link=HALL_2 if (hour + ten // 4) % 2 else HALL_5) for hour, ten in tens
    )
    assert len(report.runs) > 24
    assert coarser_runs(report, limit=len(report.runs)) == report.runs
    assert [run.seconds for run in coarser_runs(report, limit=24)] == [3600] * 24
    assert coarser_runs(report, limit=23) == (LinkRun(HALL_5, 24 * 3600),)


# --- order, levels, memory ----------------------------------------------------------------------


def test_the_speaker_that_needs_attention_comes_first() -> None:
    names = {
        "ok": [reading(at("08:00"), name="ok")],
        "weak": [reading(at("08:00"), name="weak", signal_dbm=-80)],
        "gone": [reading(at("08:00", DAY_BEFORE), name="gone")],
        "lost-1": [lost(at("08:00"))],
        "lost-2": [lost(at("08:00")), lost(at("08:01"))],
    }
    reports = [fold_speaker(name, seen, rules=rules(days=2)) for name, seen in names.items()]
    order = ranked([report for report in reports if report is not None])
    assert [report.device_id for report in order] == ["lost-2", "lost-1", "gone", "weak", "ok"]


@pytest.mark.parametrize(
    ("dbm", "level"),
    [
        (-65, SignalLevel.GOOD),
        (-66, SignalLevel.FAIR),
        (-70, SignalLevel.FAIR),
        (-71, SignalLevel.WEAK),
        (-76, SignalLevel.WEAK),
        (-77, SignalLevel.VERY_WEAK),
    ],
)
def test_a_level_holds_down_to_its_limit(dbm: int, level: SignalLevel) -> None:
    assert SignalLimits().level(dbm) == level


def _worst(samples: int) -> Iterator[Reading]:
    # Every sample changes the radio and every third one is a dropout, over one day.
    for i in range(samples):
        ts = at("00:00") + i * 86_400 // samples
        yield lost(ts) if i % 3 == 0 else reading(ts, link=Link(f"00:00:5e:00:53:{i % 40:02x}", 5300))


def _peak(samples: int) -> int:
    folded(_worst(samples))
    tracemalloc.start()
    folded(_worst(samples))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return peak


def test_memory_does_not_grow_with_the_samples() -> None:
    assert _peak(40_000) < _peak(2_000) + 20_000
```

Create `tests/wifi_samples.py`:

```python
"""Made-up readings for the tests of the daily Wi-Fi report."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_fold import FoldRules, fold_speaker
from soundtouch_watchdog.domain.wifi_report import Link, Reading, SpeakerReport, day_windows

if TYPE_CHECKING:
    from collections.abc import Iterable

VIENNA = ZoneInfo("Europe/Vienna")
DAY = date(2026, 12, 4)
SPEAKER = "F0F000000001"
HALL_5 = Link("00:00:5e:00:53:1c", 5300)
HALL_2 = Link("00:00:5e:00:53:1e", 2437)
ATTIC_5 = Link("00:00:5e:00:53:1f", 5300)


def at(clock: str, day: date = DAY) -> int:
    """Epoch seconds of a local "HH:MM" of ``day``."""
    hour, minute = clock.split(":")
    return int(datetime(day.year, day.month, day.day, int(hour), int(minute), tzinfo=VIENNA).timestamp())


def reading(ts: int, **changed: Any) -> Reading:
    """A good reading at ``ts`` on the hall's 5 GHz radio, with some fields changed."""
    fields: dict[str, Any] = {
        "ts": ts,
        "name": "Speaker A",
        "ip": "192.0.2.21",
        "reachable": True,
        "outcome": SshOutcome.OK,
        "link": HALL_5,
        "signal_dbm": -60,
        "tx_failed": None,
        "error": None,
    }
    return Reading(**{**fields, **changed})


def lost(ts: int) -> Reading:
    """A minute without Wi-Fi."""
    return reading(ts, reachable=False, outcome=SshOutcome.LOST, link=None, signal_dbm=None)


def silent(ts: int) -> Reading:
    """A minute on Wi-Fi without an answer."""
    return reading(ts, reachable=False)


def rules(*, last: date = DAY, days: int = 1, interval_s: int = 60) -> FoldRules:
    """The fold's rules for ``days`` days in Vienna."""
    return FoldRules(windows=day_windows(last, days=days, tz=VIENNA), interval_s=interval_s, tz=VIENNA)


def folded(readings: Iterable[Reading], **kwargs: Any) -> SpeakerReport:
    """The report of a speaker that has samples."""
    report = fold_speaker(SPEAKER, readings, rules=rules(**kwargs))
    assert report is not None
    return report
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_wifi_fold.py`

Expected (measured with the tests alone on the task before):

```text
ERROR tests/test_wifi_fold.py
1 error
```

- [ ] **Step 3: Write the code**

Create `src/soundtouch_watchdog/domain/wifi_fold.py`:

```python
"""One pass over a speaker's stored samples, into the records of the daily Wi-Fi report.

:func:`fold_speaker` takes the samples one at a time, oldest first, and keeps none of them: per
speaker it holds the sample before, one open hour and one open day (each a count per whole dBm value
of a fixed range, and a few counters), the finished days' records and the capped lists of
:class:`FoldRules`. So its memory grows with the days asked for, never with the samples or with how
often a speaker drops or changes its radio.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from itertools import accumulate
from typing import TYPE_CHECKING

from .text import clip, strip_control_characters
from .wifi import HOUR_S
from .wifi_report import (
    OTHER_LINKS,
    DayRow,
    HourCell,
    HourState,
    Link,
    LinkChange,
    LinkRun,
    LinkShare,
    Span,
    SpeakerReport,
    coarser_runs,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import tzinfo

    from .wifi_report import DayWindow, Reading

__all__ = ["RUNS_KEPT", "FoldRules", "fold_speaker", "ranked"]

#: The range a reading is counted in; one outside it counts at the nearer end.
_WEAKEST_DBM = -110
_STRONGEST_DBM = 0
#: Hits this far apart are one dropout in the text, and one bad spell in the HTML mail.
_SPAN_GAP_S = 300
_SPELL_GAP_S = 600
#: Spans, spells and changes kept per day; the rest is counted.
_KEPT_PER_DAY = 8
#: Radios told apart per speaker; a further one counts as "others".
_LINKS_KEPT = 12
#: Stretches of one radio kept per speaker; past them the lanes are drawn hour by hour.
RUNS_KEPT = 48
#: How long without a sample the radio before still counts as the one in use.
_LINK_HELD_S = 600
_NAME_CHARS = 60
#: Room for the changed host key's whole fix sentence, which has to stay pasteable.
_ERROR_CHARS = 400


@dataclass(frozen=True, slots=True, kw_only=True)
class FoldRules:
    """What the fold needs besides the samples.

    Attributes:
        windows: The days to report, oldest first, one after the other.
        interval_s: Seconds between two samples.
        tz: The zone times are shown in; ``None`` for the host's own.
    """

    windows: tuple[DayWindow, ...]
    interval_s: int
    tz: tzinfo | None


class _Signal:
    """The signal readings of an hour or a day, as a count per dBm value."""

    __slots__ = ("_counts", "_total", "weakest")

    def __init__(self) -> None:
        self._counts = [0] * (_STRONGEST_DBM - _WEAKEST_DBM + 1)
        self._total = 0
        self.weakest: int | None = None

    def add(self, dbm: int) -> None:
        clamped = min(max(dbm, _WEAKEST_DBM), _STRONGEST_DBM)
        self._counts[clamped - _WEAKEST_DBM] += 1
        self._total += 1
        self.weakest = clamped if self.weakest is None else min(self.weakest, clamped)

    def median(self) -> int | None:
        """The middle reading, the weaker of the two middle ones for an even count."""
        if self._total == 0:
            return None
        middle = (self._total + 1) // 2
        return next(dbm for dbm, seen in enumerate(accumulate(self._counts), start=_WEAKEST_DBM) if seen >= middle)


class _Spans:
    """Runs of bad samples, hits at most ``gap_s`` apart joined; the first few kept, all counted."""

    __slots__ = ("_gap_s", "_last", "_lost", "_silent", "_start", "count", "kept")

    def __init__(self, gap_s: int) -> None:
        self._gap_s = gap_s
        self._start = self._last = -1
        self._lost = self._silent = 0
        self.count = 0
        self.kept: list[tuple[int, int, int, int]] = []

    def add(self, ts: int, *, lost: bool) -> None:
        if self.count == 0 or ts - self._last > self._gap_s:
            self.close()
            self.count += 1
            self._start, self._lost, self._silent = ts, 0, 0
        self._last = ts
        self._lost += lost
        self._silent += not lost

    def close(self) -> None:
        """Keep the open run, while there is room for it."""
        if self._start >= 0 and len(self.kept) < _KEPT_PER_DAY:
            self.kept.append((self._start, self._last, self._lost, self._silent))
        self._start = -1


@dataclass(slots=True)
class _Hour:
    states: set[HourState] = field(default_factory=set[HourState])
    signal: _Signal = field(default_factory=_Signal)
    links: Counter[Link] = field(default_factory=Counter[Link])

    def cell(self, hour: int) -> HourCell:
        worst = next((state for state in HourState if state in self.states), HourState.NO_SAMPLES)
        used = self.links.most_common(1)
        return HourCell(hour=hour, state=worst, median_dbm=self.signal.median(), link=used[0][0] if used else None)


class _Day:
    """One open day: its counters, its open hour and the cells before it."""

    def __init__(self, window: DayWindow, rules: FoldRules) -> None:
        self._window = window
        self._rules = rules
        self._cells: list[HourCell] = []
        self._hour = _Hour()
        self._counts: Counter[HourState] = Counter()
        self._signal = _Signal()
        self._links: Counter[Link] = Counter()
        self._lost = _Spans(max(_SPAN_GAP_S, rules.interval_s))
        self._silent = _Spans(max(_SPAN_GAP_S, rules.interval_s))
        self._spells = _Spans(max(_SPELL_GAP_S, rules.interval_s))
        self._changes: list[LinkChange] = []
        self._change_count = 0
        self._last_change = 0
        self._tx_failed = self._resets = 0
        self._login_error: tuple[int, str] | None = None

    def add(self, reading: Reading, *, link: Link | None) -> None:
        self._open_hour(reading.ts)
        state = reading.state
        self._counts[state] += 1
        self._hour.states.add(state)
        if reading.signal_dbm is not None:
            self._hour.signal.add(reading.signal_dbm)
            self._signal.add(reading.signal_dbm)
        if link is not None:
            self._hour.links[link] += 1
            self._links[link] += 1
        self._note_trouble(reading, state)

    def _note_trouble(self, reading: Reading, state: HourState) -> None:
        if state is HourState.LOST:
            self._lost.add(reading.ts, lost=True)
            self._spells.add(reading.ts, lost=True)
        elif state is HourState.SILENT:
            self._silent.add(reading.ts, lost=False)
            self._spells.add(reading.ts, lost=False)
        elif state is HourState.NO_LOGIN and self._login_error is None:
            said = clip(strip_control_characters(reading.error or ""), _ERROR_CHARS)
            self._login_error = (reading.ts, said or reading.outcome.value)

    def changed(self, ts: int, *, before: Link, after: Link) -> None:
        self._hour.states.add(HourState.CHANGED)
        self._change_count += 1
        self._last_change = ts
        if len(self._changes) < _KEPT_PER_DAY:
            self._changes.append(LinkChange(ts=ts, at=self._clock(ts), before=before, after=after))

    def failed_transmits(self, grown: int, *, reset: bool) -> None:
        self._tx_failed += grown
        self._resets += reset

    def _open_hour(self, ts: int) -> None:
        while len(self._cells) < (ts - self._window.start) // HOUR_S:
            self._close_hour()

    def _close_hour(self) -> None:
        begins = self._window.start + len(self._cells) * HOUR_S
        self._cells.append(self._hour.cell(datetime.fromtimestamp(begins, tz=self._rules.tz).hour))
        self._hour = _Hour()

    def _clock(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, tz=self._rules.tz).strftime("%H:%M")

    def _told(self, spans: _Spans) -> tuple[Span, ...]:
        spans.close()
        return tuple(
            Span(
                ts=start,
                start=self._clock(start),
                end=self._clock(last),
                minutes=(last - start + self._rules.interval_s + 59) // 60,
                lost=lost,
                silent=silent,
            )
            for start, last, lost, silent in spans.kept
        )

    def row(self) -> DayRow:
        while len(self._cells) < self._window.hours:
            self._close_hour()
        failed_at, error = self._login_error or (0, None)
        return DayRow(
            window=self._window,
            cells=tuple(self._cells),
            samples=self._counts.total(),
            expected=(self._window.end - self._window.start) // self._rules.interval_s,
            lost=self._counts[HourState.LOST],
            silent=self._counts[HourState.SILENT],
            no_login=self._counts[HourState.NO_LOGIN],
            tx_failed=self._tx_failed,
            resets=self._resets,
            median_dbm=self._signal.median(),
            weakest_dbm=self._signal.weakest,
            links=tuple(LinkShare(link=link, samples=count) for link, count in self._links.most_common()),
            lost_spans=self._told(self._lost),
            lost_span_count=self._lost.count,
            silent_spans=self._told(self._silent),
            silent_span_count=self._silent.count,
            spells=self._told(self._spells),
            spell_count=self._spells.count,
            changes=tuple(self._changes),
            change_count=self._change_count,
            last_change_at=self._clock(self._last_change) if self._change_count else "",
            login_error=error,
            login_error_at="" if error is None else self._clock(failed_at),
        )


class _Runs:
    """The stretches of one radio, from the window's start; dropped once there are too many."""

    def __init__(self, start: int) -> None:
        self._until = start
        self._runs: list[LinkRun] = []
        self.overflowed = False

    def upto(self, ts: int, link: Link | None) -> None:
        """Say that ``link`` was in use until ``ts``."""
        seconds, self._until = ts - self._until, max(ts, self._until)
        if seconds <= 0 or self.overflowed:
            return
        if self._runs and self._runs[-1].link == link:
            self._runs[-1] = LinkRun(link, self._runs[-1].seconds + seconds)
        else:
            self._runs.append(LinkRun(link, seconds))
        self.overflowed = len(self._runs) > RUNS_KEPT

    def missing_until(self, ts: int, link: Link | None) -> None:
        """Say that nothing was recorded until ``ts``; a short gap keeps the radio before it."""
        self.upto(ts, link if ts - self._until <= _LINK_HELD_S else None)

    def told(self) -> tuple[LinkRun, ...]:
        return tuple(self._runs)


class _SpeakerFold:
    def __init__(self, rules: FoldRules) -> None:
        self._rules = rules
        self._rows: list[DayRow] = []
        self._day = _Day(rules.windows[0], rules)
        self._runs = _Runs(rules.windows[0].start)
        self._known: set[Link] = set()
        self._link: Link | None = None
        self._tx_failed: int | None = None
        self.latest: Reading | None = None

    def add(self, reading: Reading) -> None:
        inside = self._rules.windows[0].start <= reading.ts < self._rules.windows[-1].end
        if inside:
            self._open_day(reading.ts)
            self.latest = reading
            self._runs.missing_until(reading.ts, self._link)
        link = self._told_apart(reading.link)
        if inside:
            self._day.add(reading, link=link)
            if link is not None and self._link is not None and link != self._link:
                self._day.changed(reading.ts, before=self._link, after=link)
        self._link = link or self._link
        self._count_transmits(reading.tx_failed, inside=inside)
        if inside:
            self._runs.upto(min(reading.ts + self._rules.interval_s, self._rules.windows[-1].end), self._link)

    def _told_apart(self, link: Link | None) -> Link | None:
        if link is None or link in self._known:
            return link
        if len(self._known) >= _LINKS_KEPT:
            return OTHER_LINKS
        self._known.add(link)
        return link

    def _count_transmits(self, count: int | None, *, inside: bool) -> None:
        if count is None:
            return
        if inside and self._tx_failed is not None:
            reset = count < self._tx_failed
            self._day.failed_transmits(count if reset else count - self._tx_failed, reset=reset)
        self._tx_failed = count

    def _open_day(self, ts: int) -> None:
        while ts >= self._rules.windows[len(self._rows)].end:
            self._rows.append(self._day.row())
            self._day = _Day(self._rules.windows[len(self._rows)], self._rules)

    def report(self, device_id: str) -> SpeakerReport | None:
        if self.latest is None:
            return None
        self._open_day(self._rules.windows[-1].start)
        self._rows.append(self._day.row())
        self._runs.missing_until(self._rules.windows[-1].end, self._link)
        report = SpeakerReport(
            device_id=device_id,
            name=clip(strip_control_characters(self.latest.name), _NAME_CHARS) or device_id,
            address=self.latest.ip,
            days=tuple(self._rows),
            runs=self._runs.told(),
        )
        return _hour_by_hour(report) if self._runs.overflowed else report


def _hour_by_hour(report: SpeakerReport) -> SpeakerReport:
    # The kept runs end where the fold gave up: only the hourly cells cover the whole window.
    return SpeakerReport(
        device_id=report.device_id,
        name=report.name,
        address=report.address,
        days=report.days,
        runs=coarser_runs(report, limit=RUNS_KEPT),
    )


def fold_speaker(device_id: str, readings: Iterable[Reading], *, rules: FoldRules) -> SpeakerReport | None:
    """Fold one speaker's samples into its part of the report.

    Args:
        device_id: The speaker.
        readings: Its samples, oldest first. One before the first window only says what came
            before: its radio and its transmit counter.
        rules: The days, the interval and the zone.

    Returns:
        The speaker's report, or ``None`` when no sample lies in the window.

    Examples:
        >>> from datetime import UTC, date
        >>> from .wifi import SshOutcome
        >>> from .wifi_report import Link, Reading, day_windows
        >>> rules = FoldRules(windows=day_windows(date(1970, 1, 1), days=1, tz=UTC), interval_s=60, tz=UTC)
        >>> lost = Reading(
        ...     ts=60, name="A", ip="192.0.2.1", reachable=False, outcome=SshOutcome.LOST,
        ...     link=None, signal_dbm=None, tx_failed=None, error=None,
        ... )  # fmt: skip
        >>> report = fold_speaker("F0F000000001", [lost], rules=rules)
        >>> report.last_day.lost, report.last_day.lost_spans[0].start, report.last_day.expected
        (1, '00:01', 1440)
    """
    fold = _SpeakerFold(rules)
    for reading in readings:
        fold.add(reading)
    return fold.report(device_id)


def ranked(speakers: Sequence[SpeakerReport]) -> tuple[SpeakerReport, ...]:
    """The speakers in the order a reader should meet them.

    Most minutes without Wi-Fi on the last day first, then a speaker with no sample that day, then
    the weaker signal, then by name.
    """

    def order(speaker: SpeakerReport) -> tuple[int, bool, int, str, str]:
        day = speaker.last_day
        median = _STRONGEST_DBM if day.median_dbm is None else day.median_dbm
        return (-day.lost, day.samples > 0, median, speaker.name, speaker.device_id)

    return tuple(sorted(speakers, key=order))
```

Create `src/soundtouch_watchdog/domain/wifi_report.py`:

```python
"""The daily Wi-Fi report as data: what one speaker's link did, day by day and hour by hour.

The fold (:mod:`.wifi_fold`) builds these records from the stored samples; the plain text
(:mod:`.wifi_report_text`) and the HTML mail render the same records, so the two cannot tell
different stories. Every list in a record is capped where it is built and carries the count of what
was left out, so a record's size depends on speakers and days alone, never on samples or events.

Pure: no I/O, no clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from .wifi import HOUR_S, SshOutcome, link_key

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import tzinfo

__all__ = [
    "OTHER_LINKS",
    "DayRow",
    "DayWindow",
    "HourCell",
    "HourState",
    "Link",
    "LinkChange",
    "LinkRun",
    "LinkShare",
    "Reading",
    "SignalLevel",
    "SignalLimits",
    "Span",
    "SpeakerReport",
    "WifiReport",
    "by_clock_hour",
    "coarser_runs",
    "day_windows",
]

_CLOCK_HOURS = 24
#: The MHz a band's channel numbers count from, by the lowest frequency of the band.
_BANDS = ((5950, 5950, "6 GHz"), (4900, 5000, "5 GHz"), (0, 2407, "2.4 GHz"))
_CHANNEL_14_MHZ = 2484
_CHANNEL_WIDTH_MHZ = 5
#: How many hours one step of a coarser lane covers, tried in this order.
_COARSER_HOURS = (1, 2, 3, 4, 6, 8, 12, 24)


class SignalLevel(StrEnum):
    """How good a signal is, in words; the best first."""

    GOOD = "good"
    FAIR = "fair"
    WEAK = "weak"
    VERY_WEAK = "very weak"


@dataclass(frozen=True, slots=True, kw_only=True)
class SignalLimits:
    """The weakest reading of each level, in dBm; the settings refuse any other order.

    Attributes:
        good: The weakest good reading.
        fair: The weakest fair reading.
        weak: The weakest weak reading; anything below it is very weak.
    """

    good: int = -65
    fair: int = -70
    weak: int = -76

    def level(self, dbm: int) -> SignalLevel:
        """The level of one reading.

        Examples:
            >>> [SignalLimits().level(dbm).value for dbm in (-65, -66, -76, -77)]
            ['good', 'fair', 'weak', 'very weak']
        """
        if dbm >= self.good:
            return SignalLevel.GOOD
        if dbm >= self.fair:
            return SignalLevel.FAIR
        return SignalLevel.WEAK if dbm >= self.weak else SignalLevel.VERY_WEAK


class HourState(StrEnum):
    """The worst thing one hour held, worst first: a cell shows the first of these that happened.

    Attributes:
        LOST: The Wi-Fi link was gone in at least one sample.
        SILENT: The link was up and port 8090 did not answer.
        CHANGED: The access point or the channel changed.
        NO_LOGIN: ssh was refused or could not run, so nothing is known of the link.
        OK: Every sample was fine, on one link.
        NO_SAMPLES: Nothing was recorded.
    """

    LOST = "lost"
    SILENT = "silent"
    CHANGED = "changed"
    NO_LOGIN = "no login"
    OK = "ok"
    NO_SAMPLES = "no samples"


_WORST_FIRST = tuple(HourState)


@dataclass(frozen=True, slots=True, order=True)
class Link:
    """One radio a speaker is linked to: the access point's radio address on one frequency.

    Attributes:
        bssid: The radio address, lower case.
        freq_mhz: The channel's frequency.
    """

    bssid: str
    freq_mhz: int

    @property
    def key(self) -> str:
        """The short name the plain text uses.

        Examples:
            >>> Link("00:00:5e:00:53:1f", 5300).key, OTHER_LINKS.key
            ('1f@5300', 'others')
        """
        return "others" if self == OTHER_LINKS else str(link_key(self.bssid, self.freq_mhz))

    @property
    def channel(self) -> int:
        """The channel number.

        Examples:
            >>> [Link("", mhz).channel for mhz in (2412, 2484, 5300, 5955)]
            [1, 14, 60, 1]
        """
        if self.freq_mhz == _CHANNEL_14_MHZ:
            return 14
        base = next(base for lowest, base, _ in _BANDS if self.freq_mhz >= lowest)
        return (self.freq_mhz - base) // _CHANNEL_WIDTH_MHZ

    @property
    def band(self) -> str:
        """The band in words.

        Examples:
            >>> [Link("", mhz).band for mhz in (2412, 5300, 5955)]
            ['2.4 GHz', '5 GHz', '6 GHz']
        """
        return next(name for lowest, _, name in _BANDS if self.freq_mhz >= lowest)


#: Every link past the number the fold tells apart for one speaker.
OTHER_LINKS = Link("", 0)


@dataclass(frozen=True, slots=True, kw_only=True)
class Reading:
    """What the report takes from one stored sample.

    Attributes:
        ts: The grid minute, epoch seconds.
        name: The speaker's name at that minute.
        ip: The address probed.
        reachable: Whether port 8090 took a connect.
        outcome: How the ssh call ended.
        link: The radio, when the sample names both its address and its frequency.
        signal_dbm: The signal level.
        tx_failed: The driver's count of failed transmits since association.
        error: Why the login failed, when it did.
    """

    ts: int
    name: str
    ip: str
    reachable: bool
    outcome: SshOutcome
    link: Link | None
    signal_dbm: int | None
    tx_failed: int | None
    error: str | None

    @property
    def state(self) -> HourState:
        """What this one sample says: a changed link is seen only against the sample before it."""
        if self.outcome == SshOutcome.LOST:
            return HourState.LOST
        if self.outcome != SshOutcome.OK:
            return HourState.NO_LOGIN
        return HourState.OK if self.reachable else HourState.SILENT


@dataclass(frozen=True, slots=True, kw_only=True)
class DayWindow:
    """One local day, or what of it the report covers.

    Attributes:
        day: The local date.
        start: Epoch seconds of its first moment.
        end: Epoch seconds of the first moment after it.
    """

    day: date
    start: int
    end: int

    @property
    def hours(self) -> int:
        """How many hourly cells it has: 23, 24 or 25 for a whole day."""
        return -((self.start - self.end) // HOUR_S)


def _midnight(day: date, tz: tzinfo | None) -> int:
    # With no zone, a naive moment is read in the host's own zone.
    return int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp())


def day_windows(last: date, *, days: int, tz: tzinfo | None) -> tuple[DayWindow, ...]:
    """The ``days`` complete local days up to and including ``last``, oldest first.

    Args:
        last: The last day.
        days: How many days.
        tz: The zone the days are cut in; ``None`` for the host's own.

    Returns:
        One window per day, each as long as that day really was.

    Examples:
        >>> from zoneinfo import ZoneInfo
        >>> [w.hours for w in day_windows(date(2026, 3, 29), days=2, tz=ZoneInfo("Europe/Vienna"))]
        [24, 23]
    """
    dates = [last - timedelta(days=back) for back in range(days - 1, -1, -1)]
    return tuple(
        DayWindow(day=day, start=_midnight(day, tz), end=_midnight(day + timedelta(days=1), tz)) for day in dates
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class HourCell:
    """One hour of one speaker.

    Attributes:
        hour: The local clock hour it starts in, 0 to 23.
        state: The worst thing it held.
        median_dbm: The median signal, the weaker of the two middle readings; ``None`` without one.
        link: The radio most of its samples were on; ``None`` when none names one.
    """

    hour: int
    state: HourState
    median_dbm: int | None = None
    link: Link | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Span:
    """A run of bad samples of one day, hits a few minutes apart joined.

    Attributes:
        ts: Its first minute, epoch seconds.
        start: Its first minute as local "HH:MM".
        end: Its last hit's minute as local "HH:MM".
        minutes: How long it lasted, both ends included.
        lost: Minutes in it without Wi-Fi.
        silent: Minutes in it on Wi-Fi without an answer.
    """

    ts: int
    start: str
    end: str
    minutes: int
    lost: int = 0
    silent: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkChange:
    """A speaker moved to another radio.

    Attributes:
        ts: The minute the new radio was first seen, epoch seconds.
        at: That minute as local "HH:MM".
        before: The radio before.
        after: The radio after.
    """

    ts: int
    at: str
    before: Link
    after: Link


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkShare:
    """How many samples of a day were on one radio."""

    link: Link
    samples: int


@dataclass(frozen=True, slots=True, kw_only=True)
class DayRow:
    """One speaker's local day.

    Attributes:
        window: The day.
        cells: Its hours, from its first moment.
        samples: The samples recorded.
        expected: The samples a day this long should have.
        lost: Samples without Wi-Fi.
        silent: Samples on Wi-Fi without an answer (the text calls them slow).
        no_login: Samples whose ssh login failed.
        tx_failed: Failed transmits, summed across counter resets.
        resets: How often that counter started again.
        median_dbm: The day's median signal.
        weakest_dbm: Its weakest reading.
        links: The radios it was on, the most used first.
        lost_spans: The dropouts, at most the fold's cap, first to last.
        lost_span_count: How many dropouts there were in all.
        silent_spans: The spans without an answer, capped the same way.
        silent_span_count: How many of those there were in all.
        spells: Dropouts and missing answers together, joined over a longer gap, capped.
        spell_count: How many spells there were in all.
        changes: The changes of radio, capped.
        change_count: How many changes there were in all.
        last_change_at: The day's last change as local "HH:MM"; empty without one.
        login_error: Why the day's first failed login failed; ``None`` without one.
        login_error_at: Its minute as local "HH:MM".
    """

    window: DayWindow
    cells: tuple[HourCell, ...]
    samples: int
    expected: int
    lost: int
    silent: int
    no_login: int
    tx_failed: int
    resets: int
    median_dbm: int | None
    weakest_dbm: int | None
    links: tuple[LinkShare, ...]
    lost_spans: tuple[Span, ...]
    lost_span_count: int
    silent_spans: tuple[Span, ...]
    silent_span_count: int
    spells: tuple[Span, ...]
    spell_count: int
    changes: tuple[LinkChange, ...]
    change_count: int
    last_change_at: str
    login_error: str | None
    login_error_at: str


@dataclass(frozen=True, slots=True)
class LinkRun:
    """A stretch of time on one radio.

    Attributes:
        link: The radio; ``None`` while none is known.
        seconds: How long it lasted.
    """

    link: Link | None
    seconds: int


@dataclass(frozen=True, slots=True, kw_only=True)
class SpeakerReport:
    """One speaker over the whole window.

    Attributes:
        device_id: Its device id.
        name: Its latest name in the window.
        address: Its latest address, which says which of this host's networks it is on.
        days: Its days, oldest first; the last one is the day the report is for.
        runs: The radios it was on, in order, covering the window without a gap; hour by hour when
            it changed too often to keep each stretch.
    """

    device_id: str
    name: str
    address: str
    days: tuple[DayRow, ...]
    runs: tuple[LinkRun, ...]

    @property
    def last_day(self) -> DayRow:
        """The day the report is for."""
        return self.days[-1]

    @property
    def lost(self) -> int:
        """Samples without Wi-Fi in the whole window."""
        return sum(day.lost for day in self.days)

    @property
    def change_count(self) -> int:
        """Changes of radio in the whole window."""
        return sum(day.change_count for day in self.days)

    @property
    def links(self) -> tuple[Link, ...]:
        """The radios of its lanes, in the order they were first used."""
        return tuple(dict.fromkeys(run.link for run in self.runs if run.link is not None))


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiReport:
    """The daily report, one block of a mail.

    Attributes:
        site: The site's name.
        interval_s: Seconds between two samples, which turns samples into minutes.
        limits: The signal levels' limits.
        speakers: The speakers, the one that needs attention first (:func:`.wifi_fold.ranked`).
        access_points: A name per radio address; a radio without one is shown by its last byte.
        windows: The days covered, oldest first.
    """

    site: str
    interval_s: int
    limits: SignalLimits
    windows: tuple[DayWindow, ...]
    speakers: tuple[SpeakerReport, ...] = ()
    access_points: Mapping[str, str] = MappingProxyType({})

    def __post_init__(self) -> None:
        """Freeze the names."""
        object.__setattr__(self, "access_points", MappingProxyType(dict(self.access_points)))

    @property
    def day(self) -> date:
        """The day the report is for: the last one it covers."""
        return self.windows[-1].day

    @property
    def lost(self) -> int:
        """Samples without Wi-Fi on that day, over every speaker."""
        return sum(speaker.last_day.lost for speaker in self.speakers)

    @property
    def sampled(self) -> bool:
        """Whether any speaker has a sample on that day."""
        return any(speaker.last_day.samples for speaker in self.speakers)

    def minutes(self, samples: int) -> int:
        """How long ``samples`` samples stand for, in minutes, rounded up so a hit never reads as 0.

        Examples:
            >>> report = WifiReport(site="home", interval_s=30, limits=SignalLimits(), windows=())
            >>> report.minutes(0), report.minutes(3)
            (0, 2)
        """
        return -(-samples * self.interval_s // 60)

    def access_point(self, link: Link) -> str:
        """The name shown for a radio's access point: its name, else ``..`` and its last byte.

        Examples:
            >>> named = {"00:00:5e:00:53:1c": "hall"}
            >>> report = WifiReport(site="", interval_s=60, limits=SignalLimits(), windows=(), access_points=named)
            >>> [report.access_point(Link(bssid, 5300)) for bssid in ("00:00:5e:00:53:1c", "00:00:5e:00:53:1f")]
            ['hall', '..1f']
        """
        return self.access_points.get(link.bssid, f"..{link.bssid[-2:]}")


def by_clock_hour(cells: Sequence[HourCell]) -> tuple[HourCell | None, ...]:
    """A day's cells in 24 columns, one per clock hour, whatever the clock did that day.

    An hour the clock ran through twice becomes one column with its worse state and its weaker
    median; an hour the clock skipped, or one the window leaves out, is ``None``.

    Examples:
        >>> two = [HourCell(hour=2, state=HourState.OK, median_dbm=m) for m in (-60, -70)]
        >>> merged = by_clock_hour(two)
        >>> len(merged), merged[2].median_dbm, merged[3]
        (24, -70, None)
    """
    columns: list[HourCell | None] = [None] * _CLOCK_HOURS
    for cell in cells:
        there = columns[cell.hour]
        columns[cell.hour] = cell if there is None else _merged(there, cell)
    return tuple(columns)


def _merged(first: HourCell, second: HourCell) -> HourCell:
    medians = [cell.median_dbm for cell in (first, second) if cell.median_dbm is not None]
    return HourCell(
        hour=first.hour,
        state=min(first.state, second.state, key=_WORST_FIRST.index),
        median_dbm=min(medians, default=None),
        link=first.link or second.link,
    )


def coarser_runs(speaker: SpeakerReport, *, limit: int) -> tuple[LinkRun, ...]:
    """The speaker's lanes in at most ``limit`` runs, as fine as that allows.

    The runs as the fold kept them when they fit; else the radio most used in each hour, or in each
    2, 3, 4, 6, 8, 12 or 24 hours, the finest step that fits.

    Args:
        speaker: The speaker.
        limit: The most runs, at least one per day of the window.

    Returns:
        The runs, covering the same time.
    """
    if len(speaker.runs) <= limit:
        return speaker.runs
    runs: tuple[LinkRun, ...] = ()
    for hours in _COARSER_HOURS:
        runs = _hourly_runs(speaker.days, hours=hours)
        if len(runs) <= limit:
            break
    return runs


def _hourly_runs(days: Sequence[DayRow], *, hours: int) -> tuple[LinkRun, ...]:
    runs: list[LinkRun] = []
    for day in days:
        for first in range(0, len(day.cells), hours):
            seconds = min(day.window.end, day.window.start + (first + hours) * HOUR_S)
            run = LinkRun(_most_used(day.cells[first : first + hours]), seconds - day.window.start - first * HOUR_S)
            if runs and runs[-1].link == run.link:
                run = LinkRun(run.link, runs.pop().seconds + run.seconds)
            runs.append(run)
    return tuple(runs)


def _most_used(cells: Sequence[HourCell]) -> Link | None:
    links = [cell.link for cell in cells if cell.link is not None]
    # max() keeps the first of equals, so a tie goes to the radio used first.
    return max(links, key=links.count, default=None)
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_wifi_fold.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `43 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t2.json`:

```json
{
 "tests": [
  "tests/test_wifi_fold.py"
 ],
 "arms": [
  {
   "label": "median takes the stronger middle",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "middle = (self._total + 1) // 2",
   "new": "middle = self._total // 2 + 1"
  },
  {
   "label": "spans at the gap are split",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "ts - self._last > self._gap_s",
   "new": "ts - self._last >= self._gap_s"
  },
  {
   "label": "spans past the cap are kept",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "if self._start >= 0 and len(self.kept) < _KEPT_PER_DAY:",
   "new": "if self._start >= 0:"
  },
  {
   "label": "changes past the cap are kept",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "if len(self._changes) < _KEPT_PER_DAY:",
   "new": "if True:"
  },
  {
   "label": "counter reset counts as nothing",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "count if reset else count - self._tx_failed",
   "new": "0 if reset else count - self._tx_failed"
  },
  {
   "label": "runs never overflow",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "self.overflowed = len(self._runs) > RUNS_KEPT",
   "new": "self.overflowed = False"
  },
  {
   "label": "a long gap keeps the radio",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "link if ts - self._until <= _LINK_HELD_S else None",
   "new": "link"
  },
  {
   "label": "sample before the window counted",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "inside = self._rules.windows[0].start <= reading.ts <",
   "new": "inside = reading.ts <"
  },
  {
   "label": "links without bound",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "if len(self._known) >= _LINKS_KEPT:",
   "new": "if False:"
  },
  {
   "label": "ranked by name first",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "return (-day.lost, day.samples > 0, median,",
   "new": "return (0, day.samples > 0, median,"
  },
  {
   "label": "no-data day ranked last",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "return (-day.lost, day.samples > 0, median,",
   "new": "return (-day.lost, day.samples == 0, median,"
  },
  {
   "label": "a change of radio unseen",
   "file": "src/soundtouch_watchdog/domain/wifi_fold.py",
   "old": "link is not None and self._link is not None and link != self._link",
   "new": "link is not None and self._link is not None and False"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t2.json" --python .venv/bin/python --timeout 120`

Expected: 12 of 12 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(wifi): fold stored samples into the records of the daily report` as the one line of `$SCR/t2-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/wifi_fold.py \
    src/soundtouch_watchdog/domain/wifi_report.py \
    tests/test_wifi_fold.py \
    tests/wifi_samples.py
git -C "$WT" commit -F "$SCR/t2-msg.txt"
```

### Task 3: Stream one speaker's samples from the store

One range query over the primary key, one row at a time. The false reason for the SQLite floor goes out of the code.

**Files:**
- Modify: `src/soundtouch_watchdog/domain/errors.py`
- Modify: `src/soundtouch_watchdog/domain/wifi_report.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Modify: `src/soundtouch_watchdog/adapters/store/sqlite.py`
- Test: `tests/test_store_sqlite.py`

**Skills:** none

**Interfaces:**
- Consumes: `Reading`, `Link` (Task 2); `WatchdogDb.device_ids()`
- Produces:
  - `WatchdogDb.readings(device_id, *, since, until) -> Generator[Reading]`; `radio_link(bssid, freq_mhz) -> Link | None`
  - ports `SampleReader` and `OpenSamples` in `application/ports.py`

**Out of scope** - do NOT touch, though they look related:
- the schema and its migrations - no column and no index is added.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- the primary key of `sample` is not `(device_id, ts)`.

- [ ] **Step 1: Write the tests**

Patch `tests/test_store_sqlite.py`:

```diff
diff --git a/tests/test_store_sqlite.py b/tests/test_store_sqlite.py
index 2118c15..a2d173c 100644
--- a/tests/test_store_sqlite.py
+++ b/tests/test_store_sqlite.py
@@ -50,12 +50,13 @@ from soundtouch_watchdog.domain.wifi import (
     WifiSetEntry,
     WifiSpeaker,
 )
+from soundtouch_watchdog.domain.wifi_report import Link, Reading
 
 if TYPE_CHECKING:
     from collections.abc import Callable
     from pathlib import Path
 
-    from soundtouch_watchdog.application.ports import SamplerStore, SampleSink, WifiSetStore
+    from soundtouch_watchdog.application.ports import SampleReader, SamplerStore, SampleSink, WifiSetStore
 
 pytestmark = pytest.mark.os_linux
 
@@ -786,6 +787,65 @@ def test_vacuum_returns_every_free_page_after_a_large_delete(tmp_path: Path) ->
     assert left == 0
 
 
+# ------------------------------------------------------------------------------------ report reads
+
+
+def test_readings_gives_one_speakers_span_in_time_order_with_its_end_left_out(tmp_path: Path) -> None:
+    path = _db_path(tmp_path)
+    with _open(path) as db:
+        for ts in (MINUTE + 180, MINUTE, MINUTE + 60, MINUTE + 120):
+            db.write_round([_sample(SPEAKER_1, ts), _sample(SPEAKER_2, ts)])
+    reader: SampleReader = _open(path, read_only=True)
+    with reader:
+        read = list(reader.readings(SPEAKER_1, since=MINUTE + 60, until=MINUTE + 180))
+    assert [reading.ts for reading in read] == [MINUTE + 60, MINUTE + 120]
+    assert read[0] == Reading(
+        ts=MINUTE + 60,
+        name="Speaker 1",
+        ip="192.0.2.5",
+        reachable=True,
+        outcome=SshOutcome.OK,
+        link=Link("f0:f0:00:00:00:1f", 5300),
+        signal_dbm=-61,
+        tx_failed=1,
+        error=None,
+    )
+
+
+def test_readings_of_a_lost_minute_has_no_link_and_keeps_its_error(tmp_path: Path) -> None:
+    path = _db_path(tmp_path)
+    lost = _sample(
+        reachable=False, ssh_outcome=SshOutcome.LOST, connected=None, bssid=None, freq_mhz=None, signal_dbm=None,
+        tx_failed=None, error="timed out",
+    )  # fmt: skip
+    with _open(path) as db:
+        db.write_round([lost])
+        [read] = db.readings(SPEAKER_1, since=0, until=NOW * 2)
+    assert (read.reachable, read.outcome, read.link, read.signal_dbm) == (False, SshOutcome.LOST, None, None)
+    assert (read.tx_failed, read.error) == (None, "timed out")
+
+
+def test_a_refusal_in_the_middle_of_readings_is_the_stores_error(tmp_path: Path) -> None:
+    path = _db_path(tmp_path)
+    with _open(path) as db:
+        for start in range(0, 6000, 500):
+            db.write_round([_sample(ts=MINUTE + 60 * (start + i), error="x" * 190) for i in range(500)])
+        db.vacuum()
+    # Past the first pages: the read starts well and meets the damage on a later row.
+    size = path.stat().st_size
+    with path.open("r+b") as file:
+        file.seek(size // 2)
+        file.write(b"\xff" * (size // 4))
+    with _open(path, read_only=True) as db:
+        rows = db.readings(SPEAKER_1, since=0, until=NOW * 2)
+        next(rows)
+        with pytest.raises(_REFUSALS) as refused:
+            for _ in rows:
+                pass
+    assert isinstance(refused.value, WifiStoreError)
+    assert refused.value.fault is StoreFault.DAMAGED
+
+
 # ---------------------------------------------------------------------------------------- Wi-Fi set
 
 
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_store_sqlite.py`

Expected (measured with the tests alone on the task before):

```text
FAILED tests/test_store_sqlite.py::test_a_refusal_in_the_middle_of_readings_is_the_stores_error
FAILED tests/test_store_sqlite.py::test_readings_gives_one_speakers_span_in_time_order_with_its_end_left_out
FAILED tests/test_store_sqlite.py::test_readings_of_a_lost_minute_has_no_link_and_keeps_its_error
3 failed, 75 passed
```

- [ ] **Step 3: Write the code**

Patch `src/soundtouch_watchdog/domain/errors.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/errors.py b/src/soundtouch_watchdog/domain/errors.py
index 7d4dc3e..605cf13 100644
--- a/src/soundtouch_watchdog/domain/errors.py
+++ b/src/soundtouch_watchdog/domain/errors.py
@@ -494,22 +494,19 @@ def _dotted(version: tuple[int, ...]) -> str:
 class SqliteTooOldError(Exception):
     """The SQLite library this Python links is older than the oldest the Wi-Fi store runs on.
 
-    The report's queries use window functions and ``FILTER``, which SQLite 3.30 brought.
-
     Attributes:
         found: The linked library's version.
         floor: The oldest version the store runs on.
 
     Example:
         >>> str(SqliteTooOldError((3, 29, 9), floor=(3, 30, 0)))
-        'SQLite 3.29.9 is linked, but the Wi-Fi store needs SQLite 3.30.0 or newer (window functions, FILTER)'
+        'SQLite 3.29.9 is linked, but the Wi-Fi store needs SQLite 3.30.0 or newer'
     """
 
     def __init__(self, found: tuple[int, int, int], *, floor: tuple[int, int, int]) -> None:
         """Name both versions in the message."""
         super().__init__(
-            f"SQLite {_dotted(found)} is linked, but the Wi-Fi store needs SQLite {_dotted(floor)} or newer "
-            "(window functions, FILTER)"
+            f"SQLite {_dotted(found)} is linked, but the Wi-Fi store needs SQLite {_dotted(floor)} or newer"
         )
         self.found = found
         self.floor = floor
```

Patch `src/soundtouch_watchdog/domain/wifi_report.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/wifi_report.py b/src/soundtouch_watchdog/domain/wifi_report.py
index ca6453a..a63e9e8 100644
--- a/src/soundtouch_watchdog/domain/wifi_report.py
+++ b/src/soundtouch_watchdog/domain/wifi_report.py
@@ -41,6 +41,7 @@ __all__ = [
     "by_clock_hour",
     "coarser_runs",
     "day_windows",
+    "radio_link",
 ]
 
 _CLOCK_HOURS = 24
@@ -158,6 +159,31 @@ class Link:
         return next(name for lowest, _, name in _BANDS if self.freq_mhz >= lowest)
 
 
+#: The frequencies a speaker's radio can be on, all three bands with room to spare.
+_FREQUENCIES_MHZ = range(2400, 7200)
+
+
+def radio_link(bssid: str | None, freq_mhz: int | None) -> Link | None:
+    """The radio two stored columns name, or ``None`` when they name none.
+
+    Args:
+        bssid: The radio address, when the speaker gave one.
+        freq_mhz: The frequency, when the speaker gave one.
+
+    Returns:
+        The radio; ``None`` when either is missing or the frequency is no Wi-Fi channel's.
+
+    Examples:
+        >>> radio_link("00:00:5E:00:53:1F", 5300)
+        Link(bssid='00:00:5e:00:53:1f', freq_mhz=5300)
+        >>> radio_link("00:00:5E:00:53:1F", 0) is None
+        True
+    """
+    if not bssid or freq_mhz is None or freq_mhz not in _FREQUENCIES_MHZ:
+        return None
+    return Link(bssid.lower(), freq_mhz)
+
+
 #: Every link past the number the fold tells apart for one speaker.
 OTHER_LINKS = Link("", 0)
 
```

Patch `src/soundtouch_watchdog/application/ports.py`:

```diff
diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index 0ab1123..ba8c12d 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -15,7 +15,7 @@ from __future__ import annotations
 from typing import TYPE_CHECKING, Any, Protocol
 
 if TYPE_CHECKING:
-    from collections.abc import Callable, Mapping, Sequence
+    from collections.abc import Callable, Iterator, Mapping, Sequence
     from contextlib import AbstractContextManager
     from pathlib import Path
 
@@ -32,6 +32,7 @@ if TYPE_CHECKING:
     from ..domain.repair_types import AdoptAttempt, RepairWrite
     from ..domain.wedge_repair import PressAttempt
     from ..domain.wifi import RoundWritten, Sample, StoredWifiSet, WifiSetEntry, WifiSpeaker
+    from ..domain.wifi_report import Reading
     from .accept import AcceptOutcome, AcceptRequest
     from .install_ports import InstallPorts
     from .release_speaker import ReleaseOutcome, ReleaseRequest
@@ -441,6 +442,40 @@ class StateStore(Protocol):
         ...
 
 
+class SampleReader(Protocol):
+    """The stored samples as the daily Wi-Fi report reads them."""
+
+    def device_ids(self) -> tuple[str, ...]:
+        """The speakers that have samples.
+
+        Raises:
+            WifiStoreError: The read was refused.
+        """
+        ...
+
+    def readings(self, device_id: str, *, since: int, until: int) -> Iterator[Reading]:
+        """One speaker's samples from ``since`` up to but not including ``until``, oldest first, one at a time.
+
+        Raises:
+            WifiStoreError: The read was refused, at its start or on a later row.
+        """
+        ...
+
+
+class OpenSamples(Protocol):
+    """Open the stored samples for reading; nothing is created or migrated.
+
+    Raises:
+        DatabaseMissingError: No sample was ever stored.
+        DatabaseNewerError: A newer release wrote the file.
+        DatabaseOlderError: ``serve`` has not migrated the file yet.
+        SqliteTooOldError: The linked SQLite is older than the store's floor.
+        WifiStoreError: The database refused the open.
+    """
+
+    def __call__(self) -> AbstractContextManager[SampleReader]: ...
+
+
 class ProbeStateAccess(Protocol):
     """Prove whether this user may write the state at ``path``, without writing the state.
 
```

Patch `src/soundtouch_watchdog/adapters/store/sqlite.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/store/sqlite.py b/src/soundtouch_watchdog/adapters/store/sqlite.py
index 1bc74d2..7b5c730 100644
--- a/src/soundtouch_watchdog/adapters/store/sqlite.py
+++ b/src/soundtouch_watchdog/adapters/store/sqlite.py
@@ -30,7 +30,8 @@ creates a new one. A file that is only busy is no damage: it is left for the ope
 Memory: :meth:`WatchdogDb.write_round` holds the one round it is given and the readings of it that
 did not fit (at most one per whole-number column of each sample), :meth:`WatchdogDb.record_wifi_set`
 the one set; :meth:`WatchdogDb.wifi_speakers` and :meth:`WatchdogDb.device_ids` hold one entry per
-speaker, bounded by the speakers sampled within the retention window. Retention and vacuum run
+speaker, bounded by the speakers sampled within the retention window.
+:meth:`WatchdogDb.readings` holds one row at a time, whatever the span asked for. Retention and vacuum run
 inside SQLite and load nothing. SQLite's page cache is capped at 2 MB per connection
 (``cache_size=-2000``), and ``serve`` holds two at most: the sampler's, and a pass's while it writes
 the set. Nothing grows with the number of stored samples. On disk, the ``-wal`` may grow while a
@@ -47,7 +48,7 @@ import sqlite3
 import time
 from contextlib import contextmanager
 from types import MappingProxyType
-from typing import TYPE_CHECKING, Final, Self, get_type_hints
+from typing import TYPE_CHECKING, Any, Final, Self, get_type_hints
 
 from ...domain.errors import (
     DatabaseMissingError,
@@ -66,10 +67,12 @@ from ...domain.wifi import (
     NetworkState,
     RoundWritten,
     Sample,
+    SshOutcome,
     StoredWifiSet,
     UnstoredReading,
     WifiSpeaker,
 )
+from ...domain.wifi_report import Reading, radio_link
 
 if TYPE_CHECKING:
     from collections.abc import Callable, Collection, Generator, Mapping, Sequence
@@ -95,7 +98,7 @@ __all__ = [
 #: The database's file name in ``serve``'s state directory.
 DB_FILE_NAME = "watchdog.sqlite"
 
-#: The oldest SQLite the store runs on: the report's queries use window functions and ``FILTER``.
+#: The oldest SQLite the store is built for (design section 7.1).
 SQLITE_FLOOR: tuple[int, int, int] = (3, 30, 0)
 
 #: Schema version 1 (design section 7.2).
@@ -170,6 +173,11 @@ _SAMPLE_FIELDS = tuple(field.name for field in dataclasses.fields(Sample))
 _SQLITE_INTEGER = range(-(2**63), 2**63)
 #: The sample's whole-number readings, the numbers a speaker prints: a row may hold any of them absent.
 _INTEGER_READINGS = frozenset(name for name, hint in get_type_hints(Sample).items() if hint == int | None)
+#: One speaker's samples of a span in time order: a range of the primary key, so nothing is sorted.
+_READINGS = (
+    "SELECT ts, name, ip, reachable, ssh_outcome, bssid, freq_mhz, signal_dbm, tx_failed, error "
+    "FROM sample WHERE device_id = ? AND ts >= ? AND ts < ? ORDER BY ts"
+)
 _INSERT_SAMPLE = "INSERT OR IGNORE INTO sample VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
 # seen_at is set on insert only because the column is NOT NULL; _MARK_SEEN stamps every entry's row.
 _UPSERT_SPEAKER = (
@@ -509,6 +517,22 @@ def _parsed_speaker(row: tuple[object, ...]) -> WifiSpeaker | None:
         return None
 
 
+def _reading(row: tuple[Any, ...]) -> Reading:
+    """One row of :data:`_READINGS`; the schema's CHECK keeps the outcome one of the known ones."""
+    ts, name, ip, reachable, outcome, bssid, freq_mhz, signal_dbm, tx_failed, error = row
+    return Reading(
+        ts=ts,
+        name=name,
+        ip=ip,
+        reachable=bool(reachable),
+        outcome=SshOutcome(outcome),
+        link=radio_link(bssid, freq_mhz),
+        signal_dbm=signal_dbm,
+        tx_failed=tx_failed,
+        error=error,
+    )
+
+
 def _record_entry(connection: sqlite3.Connection, entry: WifiSetEntry, *, read_at: int) -> None:
     """Write one speaker's line of the set, as its state says."""
     address = entry.address.text
@@ -680,6 +704,28 @@ class WatchdogDb:
             rows = self._connection.execute(_DEVICE_IDS)
             return tuple(str(row[0]) for row in rows)
 
+    def readings(self, device_id: str, *, since: int, until: int) -> Generator[Reading]:
+        """Read one speaker's samples of a span, oldest first, one row at a time.
+
+        The read runs while the caller iterates and keeps its snapshot of the file until the caller
+        is done, which holds back the ``-wal`` checkpoint: a caller finishes one speaker before it
+        does anything slow.
+
+        Args:
+            device_id: The speaker.
+            since: The first minute wanted, epoch seconds.
+            until: The first minute no longer wanted.
+
+        Yields:
+            What the daily report takes from each sample.
+
+        Raises:
+            WifiStoreError: The read was refused, at its start or on a later row.
+        """
+        with _translated():
+            for row in self._connection.execute(_READINGS, (device_id, since, until)):
+                yield _reading(row)
+
     def wifi_speakers(self) -> StoredWifiSet:
         """Read the speakers the set marks Wi-Fi, parsed through the domain's address and interface.
 
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_store_sqlite.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `78 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t3.json`:

```json
{
 "tests": [
  "tests/test_store_sqlite.py"
 ],
 "arms": [
  {
   "label": "the end is included",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "ts >= ? AND ts < ? ORDER BY ts",
   "new": "ts >= ? AND ts <= ? ORDER BY ts"
  },
  {
   "label": "the start is left out",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "ts >= ? AND ts < ? ORDER BY ts",
   "new": "ts > ? AND ts < ? ORDER BY ts"
  },
  {
   "label": "newest first",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "ts < ? ORDER BY ts\"",
   "new": "ts < ? ORDER BY ts DESC\""
  },
  {
   "label": "a refusal on a later row escapes",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "        with _translated():\n            for row in self._connection.execute(_READINGS",
   "new": "        with contextlib.nullcontext():\n            for row in self._connection.execute(_READINGS"
  },
  {
   "label": "a frequency of 0 is a radio",
   "file": "src/soundtouch_watchdog/domain/wifi_report.py",
   "old": "freq_mhz is None or freq_mhz not in _FREQUENCIES_MHZ",
   "new": "freq_mhz is None",
   "tests": [
    "src/soundtouch_watchdog/domain/wifi_report.py"
   ]
  },
  {
   "label": "the radio's case is kept",
   "file": "src/soundtouch_watchdog/domain/wifi_report.py",
   "old": "return Link(bssid.lower(), freq_mhz)",
   "new": "return Link(bssid, freq_mhz)",
   "tests": [
    "src/soundtouch_watchdog/domain/wifi_report.py"
   ]
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t3.json" --python .venv/bin/python --timeout 120`

Expected: 6 of 6 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(store): stream one speaker's stored samples for the daily report` as the one line of `$SCR/t3-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/errors.py \
    src/soundtouch_watchdog/domain/wifi_report.py \
    src/soundtouch_watchdog/application/ports.py \
    src/soundtouch_watchdog/adapters/store/sqlite.py \
    tests/test_store_sqlite.py
git -C "$WT" commit -F "$SCR/t3-msg.txt"
```

### Task 4: The report as plain text and as a message

Letters per hour, events per day, the table of figures, and the subject alone or after another message.

**Files:**
- Modify: `src/soundtouch_watchdog/domain/mail_document.py`
- Modify: `src/soundtouch_watchdog/domain/mail_text.py`
- Modify: `src/soundtouch_watchdog/domain/wifi_fold.py`
- Modify: `src/soundtouch_watchdog/domain/wifi_report.py`
- Create: `src/soundtouch_watchdog/domain/wifi_report_message.py`
- Create: `src/soundtouch_watchdog/domain/wifi_report_text.py`
- Test: `tests/test_wifi_report_text.py` (new)
- Test: `tests/wifi_samples.py`

**Skills:** none

**Interfaces:**
- Consumes: the records of Task 2; `Message.followed_by`, `Document`
- Produces:
  - `wifi_report_lines(report) -> list[str]`; `with_wifi_report(message: Message | None, report) -> Message`; `WifiReport` is a `Block` of a `Document`

**Out of scope** - do NOT touch, though they look related:
- `html_mail.py` beyond what a new block needs to stay type-complete - Task 5 draws it.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- a `Document`'s blocks are rendered in another place than `mail_text.py` and `html_mail.py`.

- [ ] **Step 1: Write the tests**

Create `tests/test_wifi_report_text.py`:

```python
"""The daily Wi-Fi report in words: its plain text and the message it makes."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest
from wifi_samples import ATTIC_5, DAY, HALL_2, HALL_5, at, lost, reading, report_of, silent

from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.mail_document import Document, Note, Summary
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_report_message import with_wifi_report
from soundtouch_watchdog.domain.wifi_report_text import wifi_report_lines

if TYPE_CHECKING:
    from soundtouch_watchdog.domain.wifi_report import Link, Reading, WifiReport

DAY_BEFORE = DAY - timedelta(days=1)
A, B = "F0F000000001", "F0F000000002"

GOLDEN = """\
Wi-Fi per speaker and day on home, 2026-12-03 to 2026-12-04.

Legend: D dropout (Wi-Fi link gone)  N not reachable (port 8090 silent)
        C link change (access point or channel)  ? no ssh login
        . ok  - no samples

Access points: 1c = ap-hall

Speaker A
              0     6     12    18   23
  2026-12-04  ..-.D...NCC.-----------?  lost 2  slow 1  links 1c@5300:10 1e@2437:1
  2026-12-03  -----------------------.  lost 0  slow 0  links 1c@5300:1
  events 2026-12-04:
    04:00-04:03 dropout, 2 of 4 minutes lost
    08:00 not reachable, 1 of 1 minutes without an answer
    09:00 link 1c@5300 -> 1e@2437
    10:00 link 1e@2437 -> 1c@5300
    23:30 no ssh login: ssh refused

Speaker B
              0     6     12    18   23
  2026-12-04  ------------------------  lost 0  slow 0  links none
  2026-12-03  ------------.-----------  lost 0  slow 0  links 1f@5300:1

day         speaker    samples  lost  slow  nologin  tx_failed+  resets  links
2026-12-04  Speaker A  14/1440  2     1     1        7           0       1c@5300:10 1e@2437:1
2026-12-03  Speaker A  1/1440   0     0     0        0           0       1c@5300:1
2026-12-04  Speaker B  0/1440   0     0     0        0           0       none
2026-12-03  Speaker B  1/1440   0     0     0        0           0       1f@5300:1"""


def _golden_report() -> WifiReport:
    hours = [reading(at(f"{hour:02d}:00")) for hour in (0, 1, 3, 5, 6, 7)]
    first = [
        reading(at("23:00", DAY_BEFORE), tx_failed=5),
        *hours,
        reading(at("04:01")),
        lost(at("04:00")),
        lost(at("04:03")),
        silent(at("08:00")),
        reading(at("09:00"), link=HALL_2),
        reading(at("10:00"), link=HALL_5, tx_failed=12),
        reading(at("11:00")),
        reading(at("23:30"), outcome=SshOutcome.REFUSED, link=None, error="ssh refused"),
    ]
    first.sort(key=lambda seen: seen.ts)
    second = [reading(at("12:00", DAY_BEFORE), name="Speaker B", link=ATTIC_5)]
    names = {HALL_5.bssid: "ap-hall", "00:00:5e:00:53:99": "never seen"}
    return report_of({A: first, B: second}, days=2, access_points=names)


def test_the_text_is_laid_out_as_the_design_shows_it() -> None:
    assert "\n".join(wifi_report_lines(_golden_report())) == GOLDEN


@pytest.mark.parametrize(
    ("last", "letters"), [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)], ids=["clock-forward", "clock-back"]
)
def test_a_day_the_clock_changed_has_a_letter_per_hour_it_had_and_says_so(last: date, letters: int) -> None:
    lines = wifi_report_lines(report_of({A: [reading(at("23:00", last))]}, last=last))
    [day] = [line for line in lines if line.startswith(f"  {last}  ")]
    assert day[14 : 14 + letters] == "-" * (letters - 1) + "."
    assert day[14 + letters :].strip().startswith("lost")
    assert "A day the clock changed has 23 or 25 letters, from its midnight on." in lines


def test_an_ordinary_week_does_not_mention_the_clock() -> None:
    assert not any("clock changed" in line for line in wifi_report_lines(_golden_report()))


def _busy_day() -> list[Reading]:
    links: list[Link] = [HALL_5, HALL_2, ATTIC_5]
    return [
        seen
        for hour in range(12)
        for seen in (lost(at(f"{hour:02d}:00")), reading(at(f"{hour:02d}:30"), link=links[hour % 3]))
    ]


def test_a_day_tells_its_first_eight_events_in_time_order_and_counts_the_rest() -> None:
    lines = wifi_report_lines(report_of({A: _busy_day()}))
    start = lines.index(f"  events {DAY}:")
    told = lines[start + 1 : start + 10]
    assert [line.split()[0] for line in told[:8]] == [
        "00:00", "01:00", "01:30", "02:00", "02:30", "03:00", "03:30", "04:00",
    ]  # fmt: skip
    # Twelve dropouts and eleven changes.
    assert told[8] == "    +15 more events"


def test_a_host_key_fix_is_told_whole() -> None:
    fix = "the host key changed; if you replaced the speaker, run: ssh-keygen -f /var/lib/w/known_hosts -R 192.0.2.21"
    seen = [reading(at("08:00"), outcome=SshOutcome.HOSTKEY, link=None, error=fix)]
    assert f"    08:00 no ssh login: {fix}" in wifi_report_lines(report_of({A: seen}))


def test_a_window_without_any_sample_asks_whether_sampling_runs() -> None:
    lines = wifi_report_lines(report_of({}))
    assert lines[-1] == "No sample was recorded in these days: is Wi-Fi sampling running?"


# --- the message --------------------------------------------------------------------------------


def test_the_report_alone_names_each_speaker_by_name_with_its_figures() -> None:
    message = with_wifi_report(None, _golden_report())
    headline = "Wi-Fi 2026-12-04: Speaker A lost 2 slow 1, Speaker B lost 0 slow 0"
    assert message.subject == f"[home] soundtouch-watchdog: {headline}"
    assert message.body == "\n".join(wifi_report_lines(_golden_report()))
    assert not message.urgent
    assert message.document is not None
    assert message.document.parts == {MessagePart.WIFI_REPORT}
    assert message.document.summary.notes == ("Wi-Fi report: 1 dropout yesterday",)


@pytest.mark.parametrize("urgent", [True, False])
def test_the_report_follows_a_message_and_keeps_its_urgency(*, urgent: bool) -> None:
    document = Document(title="s", summary=Summary(site="home", alerts=1), blocks=(Note(("x",)),))
    first = Message(subject="s", body=render_text(document), urgent=urgent, document=document)
    both = with_wifi_report(first, _golden_report())
    assert both.subject == "s; Wi-Fi 2026-12-04: Speaker A lost 2 slow 1, Speaker B lost 0 slow 0"
    assert both.body.startswith("x\n\nWi-Fi per speaker and day on home")
    assert both.urgent is urgent


def test_a_day_without_a_sample_says_so_although_the_window_has_some() -> None:
    message = with_wifi_report(None, report_of({B: [reading(at("12:00", DAY_BEFORE))]}, days=2))
    assert message.subject.endswith("Wi-Fi 2026-12-04: NO SAMPLES - is sampling running?")
    assert message.document is not None
    assert message.document.summary.notes == ("Wi-Fi report: no samples yesterday",)
    assert "2026-12-03  ------------.-----------" in message.body


def test_a_subject_names_eight_speakers_with_short_names_and_counts_the_rest() -> None:
    report = report_of({A: [reading(at("08:00"))]})
    [speaker] = report.speakers
    crowd = tuple(replace(speaker, device_id=str(i), name=f"Speaker {i} {'x' * 40}") for i in range(10))
    subject = with_wifi_report(None, replace(report, speakers=crowd)).subject
    assert subject.count(" lost ") == 8
    assert subject.endswith(", +2 more")
    assert max(len(name) for name in subject.split(": ")[-1].split(", ")) <= 24 + len(" lost 0 slow 0")
```

Patch `tests/wifi_samples.py`:

```diff
diff --git a/tests/wifi_samples.py b/tests/wifi_samples.py
index 1fe52a7..889e717 100644
--- a/tests/wifi_samples.py
+++ b/tests/wifi_samples.py
@@ -7,11 +7,18 @@ from typing import TYPE_CHECKING, Any
 from zoneinfo import ZoneInfo
 
 from soundtouch_watchdog.domain.wifi import SshOutcome
-from soundtouch_watchdog.domain.wifi_fold import FoldRules, fold_speaker
-from soundtouch_watchdog.domain.wifi_report import Link, Reading, SpeakerReport, day_windows
+from soundtouch_watchdog.domain.wifi_fold import FoldRules, fold_speaker, ranked
+from soundtouch_watchdog.domain.wifi_report import (
+    Link,
+    Reading,
+    SignalLimits,
+    SpeakerReport,
+    WifiReport,
+    day_windows,
+)
 
 if TYPE_CHECKING:
-    from collections.abc import Iterable
+    from collections.abc import Iterable, Mapping
 
 VIENNA = ZoneInfo("Europe/Vienna")
 DAY = date(2026, 12, 4)
@@ -63,3 +70,18 @@ def folded(readings: Iterable[Reading], **kwargs: Any) -> SpeakerReport:
     report = fold_speaker(SPEAKER, readings, rules=rules(**kwargs))
     assert report is not None
     return report
+
+
+def report_of(
+    speakers: Mapping[str, Iterable[Reading]], *, last: date = DAY, days: int = 1, **changed: Any
+) -> WifiReport:
+    """The report of the speakers named by their ids, those without a sample left out."""
+    rows = [fold_speaker(device, seen, rules=rules(last=last, days=days)) for device, seen in speakers.items()]
+    fields: dict[str, Any] = {
+        "site": "home",
+        "interval_s": 60,
+        "limits": SignalLimits(),
+        "windows": day_windows(last, days=days, tz=VIENNA),
+        "speakers": ranked([row for row in rows if row is not None]),
+    }
+    return WifiReport(**{**fields, **changed})
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_wifi_report_text.py`

Expected (measured with the tests alone on the task before):

```text
ERROR tests/test_wifi_report_text.py
1 error
```

- [ ] **Step 3: Write the code**

Patch `src/soundtouch_watchdog/domain/mail_document.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/mail_document.py b/src/soundtouch_watchdog/domain/mail_document.py
index 342bc2c..0d9441a 100644
--- a/src/soundtouch_watchdog/domain/mail_document.py
+++ b/src/soundtouch_watchdog/domain/mail_document.py
@@ -1,9 +1,10 @@
 """What a message says, as structure: the one source both its plain text and its HTML are drawn from.
 
-A composer (:mod:`.digest`, :mod:`.self_report`, :mod:`.clock_report`, :mod:`.account_report`, the held-back note of
-:mod:`.floor`) builds a :class:`Document` first; :func:`~.mail_text.render_text` turns it into the
-plain text every notifier sends, and the email notifier's HTML renderer turns the same records into
-a page. Nothing here knows HTML or any other markup: the records hold the words a person reads,
+A composer (:mod:`.digest`, :mod:`.self_report`, :mod:`.clock_report`, :mod:`.account_report`,
+:mod:`.wifi_report_message`, the held-back note of :mod:`.floor`) builds a :class:`Document`
+first; :func:`~.mail_text.render_text` turns it into the plain text every notifier sends, and the
+email notifier's HTML renderer turns the same records into a page. Nothing here knows HTML or any
+other markup: the records hold the words a person reads,
 already cleaned and bounded by the composer (:func:`~.digest.clean_field`; a clock repair's fix has
 a longer bound of its own, :mod:`.clock_report`), and times already shown in the configured zone.
 
@@ -23,6 +24,7 @@ from .watch import AlertKey
 if TYPE_CHECKING:
     from .findings import FindingKind
     from .message_part import MessagePart
+    from .wifi_report import WifiReport
 
 __all__ = [
     "AlertGroup",
@@ -309,7 +311,7 @@ class PresetRepairs:
 
 
 #: One block of a document, in the order the plain text tells them.
-type Block = Note | WatchdogNote | HeldNote | Alerts | FirstPassSummary | Repairs | PresetRepairs
+type Block = Note | WatchdogNote | HeldNote | Alerts | FirstPassSummary | Repairs | PresetRepairs | WifiReport
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
```

Patch `src/soundtouch_watchdog/domain/mail_text.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/mail_text.py b/src/soundtouch_watchdog/domain/mail_text.py
index c70e290..d53beb3 100644
--- a/src/soundtouch_watchdog/domain/mail_text.py
+++ b/src/soundtouch_watchdog/domain/mail_text.py
@@ -14,6 +14,8 @@ from typing import TYPE_CHECKING
 
 from .mail_document import Alerts, FirstPassSummary, HeldNote, Note, PresetRepairs, WatchdogNote
 from .text import plural
+from .wifi_report import WifiReport
+from .wifi_report_text import wifi_report_lines
 
 if TYPE_CHECKING:
     from .mail_document import AlertGroup, Block, Document, Fault, PresetRepair, Repair, Repairs
@@ -56,6 +58,8 @@ def _block_lines(block: Block) -> list[str]:
         return _first_pass_lines(block)
     if isinstance(block, PresetRepairs):
         return [_PRESET_REPAIRS_HEADING, *(line for report in block.reports for line in _preset_repair_lines(report))]
+    if isinstance(block, WifiReport):
+        return wifi_report_lines(block)
     # What is left must be Repairs: a new kind of block is a type error here, not a silent fall-through.
     return _repairs_lines(block)
 
```

Patch `src/soundtouch_watchdog/domain/wifi_fold.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/wifi_fold.py b/src/soundtouch_watchdog/domain/wifi_fold.py
index 9fa6c2d..c745fb8 100644
--- a/src/soundtouch_watchdog/domain/wifi_fold.py
+++ b/src/soundtouch_watchdog/domain/wifi_fold.py
@@ -246,6 +246,7 @@ class _Day:
             last_change_at=self._clock(self._last_change) if self._change_count else "",
             login_error=error,
             login_error_at="" if error is None else self._clock(failed_at),
+            login_error_ts=failed_at,
         )
 
 
```

Patch `src/soundtouch_watchdog/domain/wifi_report.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/wifi_report.py b/src/soundtouch_watchdog/domain/wifi_report.py
index a63e9e8..77d92d4 100644
--- a/src/soundtouch_watchdog/domain/wifi_report.py
+++ b/src/soundtouch_watchdog/domain/wifi_report.py
@@ -362,6 +362,7 @@ class DayRow:
         last_change_at: The day's last change as local "HH:MM"; empty without one.
         login_error: Why the day's first failed login failed; ``None`` without one.
         login_error_at: Its minute as local "HH:MM".
+        login_error_ts: The same minute, epoch seconds.
     """
 
     window: DayWindow
@@ -387,6 +388,7 @@ class DayRow:
     last_change_at: str
     login_error: str | None
     login_error_at: str
+    login_error_ts: int
 
 
 @dataclass(frozen=True, slots=True)
```

Create `src/soundtouch_watchdog/domain/wifi_report_message.py`:

```python
"""The daily Wi-Fi report as a message: riding after what a pass has to say, or on its own."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .digest import TOOL, Message
from .mail_document import Document, Summary
from .mail_text import render_text
from .message_part import MessagePart
from .text import clip, plural

if TYPE_CHECKING:
    from .wifi_report import WifiReport

__all__ = ["with_wifi_report"]

#: Speakers named in a subject, and how much of each name.
_NAMED = 8
_NAME_CHARS = 24


def with_wifi_report(message: Message | None, report: WifiReport) -> Message:
    """``message`` with the daily Wi-Fi report after it, or the report alone.

    Args:
        message: The notifier's message so far; ``None`` when it had nothing else to say.
        report: The report.

    Returns:
        The report after ``message``'s body and its headline after the subject, or a message of its
        own. The report is never urgent; a message it follows stays urgent if it was.

    Examples:
        >>> from datetime import UTC, date
        >>> from .wifi_report import SignalLimits, WifiReport, day_windows
        >>> windows = day_windows(date(2026, 12, 4), days=1, tz=UTC)
        >>> empty = WifiReport(site="home", interval_s=60, limits=SignalLimits(), windows=windows)
        >>> with_wifi_report(None, empty).subject
        '[home] soundtouch-watchdog: Wi-Fi 2026-12-04: NO SAMPLES - is sampling running?'
    """
    headline = f"Wi-Fi {report.day}: {_figures(report)}"
    subject = f"[{report.site}] {TOOL}: {headline}"
    document = Document(
        title=subject,
        summary=Summary(site=report.site, notes=(_note(report),)),
        blocks=(report,),
        parts=frozenset({MessagePart.WIFI_REPORT}),
    )
    alone = Message(subject=subject, body=render_text(document), urgent=False, document=document)
    if message is None:
        return alone
    return message.followed_by(alone, subject=f"{message.subject}; {headline}", urgent=message.urgent)


def _figures(report: WifiReport) -> str:
    if not report.sampled:
        return "NO SAMPLES - is sampling running?"
    speakers = sorted(report.speakers, key=lambda speaker: (speaker.name, speaker.device_id))
    told = [f"{clip(s.name, _NAME_CHARS)} lost {s.last_day.lost} slow {s.last_day.silent}" for s in speakers[:_NAMED]]
    more = len(speakers) - len(told)
    return ", ".join([*told, *([f"+{more} more"] if more else [])])


def _note(report: WifiReport) -> str:
    if not report.sampled:
        return "Wi-Fi report: no samples yesterday"
    dropouts = sum(speaker.last_day.lost_span_count for speaker in report.speakers)
    return f"Wi-Fi report: {plural(dropouts, 'dropout')} yesterday"
```

Create `src/soundtouch_watchdog/domain/wifi_report_text.py`:

```python
"""The daily Wi-Fi report as plain text: one letter per hour, the day's events, and a table.

The text is the message every notifier can send; the HTML mail draws the same records. The day table
is here alone, for a person who wants the exact figures.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from .wifi_report import HourState

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .wifi_report import DayRow, Span, SpeakerReport, WifiReport

__all__ = ["wifi_report_lines"]

_LETTERS: Final[Mapping[HourState, str]] = {
    HourState.LOST: "D",
    HourState.SILENT: "N",
    HourState.CHANGED: "C",
    HourState.NO_LOGIN: "?",
    HourState.OK: ".",
    HourState.NO_SAMPLES: "-",
}
_LEGEND = (
    "Legend: D dropout (Wi-Fi link gone)  N not reachable (port 8090 silent)",
    "        C link change (access point or channel)  ? no ssh login",
    "        . ok  - no samples",
)
_CLOCK_CHANGED = "A day the clock changed has 23 or 25 letters, from its midnight on."
_USUAL_HOURS = 24
_HOURS_HEAD = "              0     6     12    18   23"
_TABLE_HEAD = ("day", "speaker", "samples", "lost", "slow", "nologin", "tx_failed+", "resets", "links")
_EVENTS_TOLD = 8
_LINKS_TOLD = 4


def wifi_report_lines(report: WifiReport) -> list[str]:
    """The report's lines, as the plain text of a message holds them.

    Args:
        report: The report.

    Returns:
        The lines; blank ones separate its parts.
    """
    first, last = report.windows[0].day, report.windows[-1].day
    lines = [f"Wi-Fi per speaker and day on {report.site}, {first} to {last}.", "", *_LEGEND]
    if any(window.hours != _USUAL_HOURS for window in report.windows):
        lines.append(_CLOCK_CHANGED)
    if not report.speakers:
        return [*lines, "", "No sample was recorded in these days: is Wi-Fi sampling running?"]
    lines += _access_points(report)
    for speaker in report.speakers:
        lines += ["", *_speaker_lines(speaker, report)]
    return [*lines, "", *_table(report)]


def _access_points(report: WifiReport) -> list[str]:
    used = {link.bssid for speaker in report.speakers for day in speaker.days for link in (s.link for s in day.links)}
    named = [f"{bssid[-2:]} = {name}" for bssid, name in sorted(report.access_points.items()) if bssid in used]
    return ["", f"Access points: {', '.join(named)}"] if named else []


def _speaker_lines(speaker: SpeakerReport, report: WifiReport) -> list[str]:
    newest_first = speaker.days[::-1]
    lost, silent = (max(len(str(n)) for n in counts) for counts in _counts(newest_first))
    lines = [speaker.name, _HOURS_HEAD]
    for day in newest_first:
        letters = "".join(_LETTERS[cell.state] for cell in day.cells).ljust(_USUAL_HOURS)
        lines.append(
            f"  {day.window.day}  {letters}  lost {day.lost:<{lost}}  slow {day.silent:<{silent}}  {_links(day)}"
        )
    for day in newest_first:
        lines += _event_lines(day, report)
    return lines


def _counts(days: Sequence[DayRow]) -> tuple[list[int], list[int]]:
    return [day.lost for day in days], [day.silent for day in days]


def _links(day: DayRow) -> str:
    if not day.links:
        return "links none"
    told = [f"{share.link.key}:{share.samples}" for share in day.links[:_LINKS_TOLD]]
    more = len(day.links) - len(told)
    return " ".join(["links", *told, *([f"+{more} more"] if more else [])])


def _event_lines(day: DayRow, report: WifiReport) -> list[str]:
    events = [(span.ts, _dropout(span, report)) for span in day.lost_spans]
    events += [(span.ts, _silence(span, report)) for span in day.silent_spans]
    events += [(c.ts, f"{c.at} link {c.before.key} -> {c.after.key}") for c in day.changes]
    if day.login_error is not None:
        events.append((day.login_error_ts, f"{day.login_error_at} no ssh login: {day.login_error}"))
    if not events:
        return []
    total = day.lost_span_count + day.silent_span_count + day.change_count + (day.login_error is not None)
    # Each list holds the day's first few, so the first few of all are among them.
    told = [f"    {words}" for _, words in sorted(events)[:_EVENTS_TOLD]]
    more = total - len(told)
    return [f"  events {day.window.day}:", *told, *([f"    +{more} more events"] if more else [])]


def _when(span: Span) -> str:
    return span.start if span.start == span.end else f"{span.start}-{span.end}"


def _dropout(span: Span, report: WifiReport) -> str:
    return f"{_when(span)} dropout, {report.minutes(span.lost)} of {span.minutes} minutes lost"


def _silence(span: Span, report: WifiReport) -> str:
    return f"{_when(span)} not reachable, {report.minutes(span.silent)} of {span.minutes} minutes without an answer"


def _table(report: WifiReport) -> list[str]:
    rows = [_TABLE_HEAD]
    for speaker in report.speakers:
        rows += [_table_row(speaker.name, day) for day in speaker.days[::-1]]
    widths = [max(len(row[column]) for row in rows) for column in range(len(_TABLE_HEAD))]
    return ["  ".join(text.ljust(width) for text, width in zip(row, widths, strict=True)).rstrip() for row in rows]


def _table_row(name: str, day: DayRow) -> tuple[str, ...]:
    figures = (day.lost, day.silent, day.no_login, day.tx_failed, day.resets)
    return (
        str(day.window.day),
        name,
        f"{day.samples}/{day.expected}",
        *(str(figure) for figure in figures),
        _links(day).removeprefix("links "),
    )
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_wifi_report_text.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `12 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t4.json`:

```json
{
 "tests": [
  "tests/test_wifi_report_text.py"
 ],
 "arms": [
  {
   "label": "more events uncounted",
   "file": "src/soundtouch_watchdog/domain/wifi_report_text.py",
   "old": "more = total - len(told)\n    return [f\"  events",
   "new": "more = 0\n    return [f\"  events"
  },
  {
   "label": "events unsorted",
   "file": "src/soundtouch_watchdog/domain/wifi_report_text.py",
   "old": "sorted(events)[:_EVENTS_TOLD]",
   "new": "events[:_EVENTS_TOLD]"
  },
  {
   "label": "clock note missing",
   "file": "src/soundtouch_watchdog/domain/wifi_report_text.py",
   "old": "if any(window.hours != _USUAL_HOURS for window in report.windows):",
   "new": "if False:"
  },
  {
   "label": "oldest day first",
   "file": "src/soundtouch_watchdog/domain/wifi_report_text.py",
   "old": "newest_first = speaker.days[::-1]",
   "new": "newest_first = speaker.days"
  },
  {
   "label": "names of radios not used are listed",
   "file": "src/soundtouch_watchdog/domain/wifi_report_text.py",
   "old": "if bssid in used]",
   "new": "]"
  },
  {
   "label": "the report is urgent",
   "file": "src/soundtouch_watchdog/domain/wifi_report_message.py",
   "old": "urgent=message.urgent)",
   "new": "urgent=True)"
  },
  {
   "label": "no samples unsaid in the subject",
   "file": "src/soundtouch_watchdog/domain/wifi_report_message.py",
   "old": "    if not report.sampled:\n        return \"NO SAMPLES",
   "new": "    if False:\n        return \"NO SAMPLES"
  },
  {
   "label": "every speaker in the subject",
   "file": "src/soundtouch_watchdog/domain/wifi_report_message.py",
   "old": "in speakers[:_NAMED]]",
   "new": "in speakers]"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t4.json" --python .venv/bin/python --timeout 120`

Expected: 8 of 8 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(wifi): the daily report as plain text and as a message` as the one line of `$SCR/t4-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/mail_document.py \
    src/soundtouch_watchdog/domain/mail_text.py \
    src/soundtouch_watchdog/domain/wifi_fold.py \
    src/soundtouch_watchdog/domain/wifi_report.py \
    src/soundtouch_watchdog/domain/wifi_report_message.py \
    src/soundtouch_watchdog/domain/wifi_report_text.py \
    tests/test_wifi_report_text.py \
    tests/wifi_samples.py
git -C "$WT" commit -F "$SCR/t4-msg.txt"
```

### Task 5: The report in the HTML mail

Tables with background colours. The page is measured while it is built and kept under 80,000 bytes.

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/notifiers/html_mail.py`
- Create: `src/soundtouch_watchdog/adapters/notifiers/html_wifi.py`
- Create: `src/soundtouch_watchdog/adapters/notifiers/html_wifi_charts.py`
- Test: `tests/mail_page.py` (new)
- Test: `tests/test_html_wifi.py` (new)
- Test: `tests/wifi_samples.py`

**Skills:** dataviz

**Interfaces:**
- Consumes: the records of Task 2; `mail_page` colours and fonts of `html_mail.py`
- Produces:
  - `wifi_sections(report, *, room: int) -> list[str]`; `PAGE_BYTES = 80_000`; `yesterday_chart`, `window_grid`, `lane_table`, `chip`, `link_paints`
  - `tests/mail_page.py`: reads a page back with `html.parser` and computes the contrast of each text on its background

**Out of scope** - do NOT touch, though they look related:
- the look of the other cards - every other mail stays as it is.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- a pair of colours has to change to pass the contrast test: the look is approved, so ask.

- [ ] **Step 1: Write the tests**

Create `tests/mail_page.py`:

```python
"""An HTML mail read back as a tree, with the colours each piece of text is really shown in."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_VOID = frozenset({"br", "meta", "col"})
#: An opening tag ends these, up to but not past the table it stands in.
_ENDED_BY = {"td": ("td",), "tr": ("td", "tr")}


@dataclass
class Element:
    """One element: its tag, attributes, and children (elements and strings) in page order."""

    tag: str
    attrs: dict[str, str] = field(default_factory=dict[str, str])
    children: list[Element | str] = field(default_factory=list["Element | str"])

    @property
    def classes(self) -> list[str]:
        return self.attrs.get("class", "").split()

    @property
    def text(self) -> str:
        parts = [child if isinstance(child, str) else child.text for child in self.children]
        return "".join(parts).replace("\xa0", " ")

    def all(self, tag: str) -> Iterator[Element]:
        """Every element of this kind below this one, in page order."""
        for child in self.children:
            if isinstance(child, Element):
                if child.tag == tag:
                    yield child
                yield from child.all(tag)

    def own(self, tag: str) -> list[Element]:
        """The direct children of this kind."""
        return [child for child in self.children if isinstance(child, Element) and child.tag == tag]

    @property
    def fill(self) -> str | None:
        """Its own background, from the attribute or the style."""
        styled = re.search(r"(?:^|;)background:(#[0-9a-f]+)", self.attrs.get("style", ""))
        return styled[1] if styled else self.attrs.get("bgcolor")


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("page")
        self._open = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        while self._open[-1].tag in _ENDED_BY.get(tag, ()):
            self._open.pop()
        element = Element(tag, {name: value or "" for name, value in attrs})
        self._open[-1].children.append(element)
        if tag not in _VOID:
            self._open.append(element)

    def handle_endtag(self, tag: str) -> None:
        while self._open.pop().tag != tag:
            pass

    def handle_data(self, data: str) -> None:
        self._open[-1].children.append(data)


def read_page(page: str) -> Element:
    """The page as a tree; an end tag that closes nothing is an error."""
    reader = _Reader()
    reader.feed(page)
    reader.close()
    return reader.root


def dark_rules(page: str) -> dict[str, dict[str, str]]:
    """What the page's dark variant sets per class: ``background`` and ``color``."""
    dark = page.split("(prefers-color-scheme:dark){", 1)[1].split("</style>", 1)[0]
    rules = re.findall(r"\.([\w-]+)\{([^}]*)\}", dark)
    return {name: dict(re.findall(r"(background|color):(#[0-9a-f]+)", body)) for name, body in rules}


def shown_colours(element: Element, *, dark: Mapping[str, Mapping[str, str]]) -> set[tuple[str, str]]:
    """Every (text, background) pair some visible text below ``element`` is shown in."""
    pairs: set[tuple[str, str]] = set()
    _walk(element, "#000000", "#ffffff", dark, pairs)
    return pairs


def _walk(
    element: Element, text: str, fill: str, dark: Mapping[str, Mapping[str, str]], pairs: set[tuple[str, str]]
) -> None:
    if element.tag in ("head", "style", "title") or "display:none" in element.attrs.get("style", ""):
        return
    styled = re.search(r"(?:^|;)color:(#[0-9a-f]+)", element.attrs.get("style", ""))
    text, fill = styled[1] if styled else text, element.fill or fill
    for name in element.classes:
        text, fill = dark.get(name, {}).get("color", text), dark.get(name, {}).get("background", fill)
    for child in element.children:
        if isinstance(child, Element):
            _walk(child, text, fill, dark, pairs)
        elif child.strip():
            pairs.add((text, fill))


def contrast(one: str, other: str) -> float:
    """The WCAG 2 contrast ratio of two colours."""
    light, dark = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def _luminance(colour: str) -> float:
    digits = colour[1:] if len(colour) == 7 else "".join(digit * 2 for digit in colour[1:])
    channels = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
```

Create `tests/test_html_wifi.py`:

```python
"""The daily Wi-Fi report as part of an HTML mail, read back the way a mail app reads it."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from mail_page import Element, contrast, dark_rules, read_page, shown_colours
from wifi_samples import ATTIC_5, DAY, HALL_2, HALL_5, VIENNA, at, lost, reading, report_of, silent, troubled_report

from soundtouch_watchdog.adapters.notifiers import html_wifi, html_wifi_charts
from soundtouch_watchdog.adapters.notifiers.html_mail import PAGE_BYTES, MailFooter, render_html
from soundtouch_watchdog.domain.mail_document import Document, Note, Summary, WatchdogNote
from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_report import Link, Reading, WifiReport, day_windows
from soundtouch_watchdog.domain.wifi_report_message import with_wifi_report

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

A, B, C = "F0F000000001", "F0F000000002", "F0F000000003"
FOOTER = MailFooter(host="pi", version="9.9.9", notifier="email")
NAMES = {HALL_5.bssid: "ap-hall", HALL_2.bssid: "ap-hall", ATTIC_5.bssid: "ap-attic"}
GREEN, YELLOW, ORANGE, RED = "#1f8a3b", "#f5c02c", "#ee7420", "#b3202a"
BLACK, VIOLET, GREY, LIGHT_GREY = "#1f1e1c", "#6a4ce2", "#9c9890", "#e6e4df"
TRACK = "#efede8"


def _page(report: WifiReport) -> str:
    message = with_wifi_report(None, report)
    assert message.document is not None
    return render_html(message.document, footer=FOOTER)


def _cards(page: str) -> list[Element]:
    return [table for table in read_page(page).all("table") if "st-card" in table.classes]


def _card(readings: Sequence[Reading], *, days: int = 1, last: date = DAY, **changed: Any) -> Element:
    report = report_of({A: readings}, days=days, last=last, **{"access_points": NAMES, **changed})
    [_, _, card] = _cards(_page(report))
    return card


def _charts(card: Element) -> list[Element]:
    """The bars, the rows under them, the grid, then whatever lanes there are."""
    return [table for table in card.all("table") if not table.classes or table.classes == ["i"]][1:]


def _fill(cell: Element, row: Element) -> str | None:
    return cell.fill or row.fill


# --- what is on the page ------------------------------------------------------------------------


def test_the_page_opens_with_a_line_per_speaker_the_one_in_trouble_first_then_the_legend() -> None:
    report = report_of(
        {
            A: [reading(at("10:00"), signal_dbm=-50)],
            B: [reading(at("10:00"), name="Speaker B", signal_dbm=-68)],
            C: [reading(at("10:00"), name="Speaker C"), lost(at("10:01")), reading(at("10:02"), name="Speaker C")],
        }
    )
    summary, legend, *cards = _cards(_page(report))
    rows = [" ".join(row.text.split()) for row in list(summary.all("tr"))[1:]]
    assert rows == ["Speaker C-60 dBm, good, 1 min lost", "Speaker B-68 dBm, fair", "Speaker A-50 dBm, good"]
    assert summary.text.startswith("Wi-Fi report, homeFriday 4 December")
    said = " ".join(legend.text.split())
    for words in (
        "-65 or better",
        "-66 to -70",
        "-71 to -76",
        "-77 or worse",
        "no Wi-Fi",
        "no ssh login",
        "no samples",
    ):
        assert words in said
    titles = [next(card.all("strong")).text for card in cards]
    badges = [next(span.text for span in card.all("span") if "st-badge" in span.classes) for card in cards]
    assert list(zip(titles, badges, strict=True)) == [
        ("Speaker C", "\u00d7 DROPOUTS"), ("Speaker B", "\u2713 OK"), ("Speaker A", "\u2713 OK"),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("seen", "badge"),
    [
        ([reading(at("10:00"), signal_dbm=-71)], "WEAK SIGNAL"),
        ([reading(at("10:00"), signal_dbm=-70)], "\u2713 OK"),
        ([reading(at("10:00"), outcome=SshOutcome.REFUSED, link=None, signal_dbm=None)], "NO LOGIN"),
        ([lost(at("10:00")), reading(at("10:01"), signal_dbm=-80)], "\u00d7 DROPOUTS"),
    ],
    ids=["weak", "fair", "no-login", "lost-and-weak"],
)
def test_the_badge_says_the_worst_of_yesterday_in_words(seen: list[Reading], badge: str) -> None:
    assert [span.text for span in _card(seen).all("span") if "st-badge" in span.classes] == [badge]


def test_a_speaker_without_a_sample_yesterday_says_so() -> None:
    card = _card([reading(at("10:00", DAY - timedelta(days=1)))], days=2)
    assert "NO SAMPLES" in card.text
    assert "No Wi-Fi: 0 min yesterday, 0 min in 2 days." in card.text


def test_the_figures_give_minutes_not_samples() -> None:
    before = DAY - timedelta(days=1)
    seen = [lost(at("09:00", before)), reading(at("10:00"), signal_dbm=-60), lost(at("11:00")), lost(at("11:01"))]
    seen.append(reading(at("12:00"), signal_dbm=-74))
    card = _card(seen, days=2, interval_s=120)
    assert "Weakest -74 dBm. No Wi-Fi: 4 min yesterday, 6 min in 2 days." in card.text


def test_a_window_without_any_sample_asks_whether_sampling_runs() -> None:
    summary, _legend = _cards(_page(report_of({})))
    assert "is Wi-Fi sampling running?" in summary.text


# --- yesterday ----------------------------------------------------------------------------------


def _columns(bars: Element) -> list[list[tuple[int, str | None]]]:
    """Each hour's parts from the top, as (height in px, colour): rowspans laid out as a browser does."""
    rows = bars.own("tr")
    heights = [int(row.attrs["height"]) for row in rows]
    columns: list[list[tuple[int, str | None]]] = [[] for _ in range(25)]
    free_from = [0] * 25
    for index, row in enumerate(rows):
        cells = iter(row.own("td"))
        for column in range(25):
            if free_from[column] == index:
                cell = next(cells)
                free_from[column] += int(cell.attrs.get("rowspan", "1"))
                columns[column].append((sum(heights[index : free_from[column]]), _fill(cell, row)))
        assert next(cells, None) is None
    assert set(free_from) == {len(rows)}
    return columns[1:]


def test_each_hour_of_yesterday_is_a_bar_as_high_and_as_coloured_as_its_median() -> None:
    signals = {0: -30, 1: -65, 2: -66, 3: -71, 4: -77, 5: -100}
    card = _card([reading(at(f"{hour:02d}:30"), signal_dbm=dbm) for hour, dbm in signals.items()])
    columns = _columns(_charts(card)[0])
    assert columns[:7] == [
        [(72, GREEN)],
        [(36, TRACK), (36, GREEN)],
        [(36, TRACK), (36, YELLOW)],
        [(42, TRACK), (30, ORANGE)],
        [(54, TRACK), (18, RED)],
        [(66, TRACK), (6, RED)],
        [(72, TRACK)],
    ]
    assert columns[7:] == [[(72, TRACK)]] * 17


def test_under_the_bars_stand_the_hour_s_mark_and_its_channel() -> None:
    seen = [reading(at(f"{hour:02d}:00")) for hour in range(8)]
    seen += [reading(at(f"{hour:02d}:00"), link=HALL_2) for hour in range(8, 12)]
    seen += [lost(at("12:00")), silent(at("13:00")), reading(at("14:00"), outcome=SshOutcome.REFUSED, link=None)]
    card = _card(seen)
    events, channels, axis = _charts(card)[1].own("tr")
    marks = [(cell.text, _fill(cell, events)) for cell in events.own("td")[1:]]
    assert marks[7:16] == [
        ("", None), ("\u21c4", None), ("", None), ("", None), ("", None), ("\u00d7", BLACK), ("!", VIOLET), ("?", GREY),
        ("\u2013", LIGHT_GREY),
    ]  # fmt: skip
    stretches = [(cell.text, cell.attrs.get("colspan")) for cell in channels.own("td")[1:]]
    assert stretches == [("60, ap-hall", "8"), ("6", "4"), ("\u2013", None), ("", None), ("\u2013", "10")]
    assert [cell.text for cell in axis.own("td")] == ["", "0:00", "6:00", "12:00", "18:00"]


# --- the window ---------------------------------------------------------------------------------


def test_the_grid_has_a_row_per_day_newest_first_with_marks_over_colours_and_medians() -> None:
    before = DAY - timedelta(days=1)
    seen = [reading(at("00:00", before), signal_dbm=-80), lost(at("01:00", before))]
    seen += [reading(at("00:00")), reading(at("01:00"), signal_dbm=-68, link=ATTIC_5), silent(at("02:00"))]
    seen += [reading(at("03:00"), outcome=SshOutcome.HOSTKEY, link=None, signal_dbm=None)]
    grid = _charts(_card(seen, days=2))[2]
    first, second, axis = grid.own("tr")
    looks = [[(cell.text, _fill(cell, row)) for cell in row.own("td")] for row in (first, second)]
    assert [look[0][0] for look in looks] == ["Fri 4", "Thu 3"]
    assert [len(look) for look in looks] == [26, 26]
    dash = ("\u2013", LIGHT_GREY)
    assert looks[0][1:6] == [("", GREEN), ("\u21c4", YELLOW), ("!", VIOLET), ("?", GREY), dash]
    assert looks[1][1:4] == [("", RED), ("\u00d7", BLACK), dash]
    assert [look[-1][0] for look in looks] == ["-60", "-80"]
    assert axis.text.endswith("dBm")


@pytest.mark.parametrize(
    ("last", "hour"), [(date(2026, 3, 29), 2), (date(2026, 10, 25), None)], ids=["clock-forward", "clock-back"]
)
def test_a_day_the_clock_changed_keeps_24_columns_under_the_right_hours(last: date, hour: int | None) -> None:
    start, end = (day_windows(last, days=1, tz=VIENNA)[0].start, day_windows(last, days=1, tz=VIENNA)[0].end)
    seen = [reading(ts) for ts in range(start, end, 3600)] + [lost(at("18:30", last))]
    grid = _charts(_card(sorted(seen, key=lambda r: r.ts), last=last))[2]
    row = grid.own("tr")[0]
    cells = row.own("td")[1:-1]
    assert len(cells) == 24
    assert [index for index, cell in enumerate(cells) if cell.text == "\u00d7"] == [18]
    assert [index for index, cell in enumerate(cells) if _fill(cell, row) == "#fbfbfa"] == (
        [] if hour is None else [hour]
    )


def test_the_dark_variant_never_loses_a_day_full_of_dropouts() -> None:
    # The black of "no Wi-Fi" turns white in the dark: the row's class says so, and marks beside it keep theirs.
    seen = [lost(at(f"{hour:02d}:00")) for hour in range(20)] + [silent(at("21:00"))]
    row = _charts(_card(seen))[2].own("tr")[0]
    assert (row.fill, row.classes) == (BLACK, ["x"])
    assert row.own("td")[22].attrs["style"] == "color:#fff"


# --- channel and access point -------------------------------------------------------------------


def _hourly(links: Sequence[Link], **changed: Any) -> list[Reading]:
    start = day_windows(DAY, days=1, tz=VIENNA)[0].start
    return [
        reading(start + hour * 3600 + minute * 60, link=links[hour * len(links) // 24], **changed)
        for hour in range(24)
        for minute in range(0, 60, 5)
    ]


def test_a_speaker_that_moved_gets_a_lane_per_radio_with_its_share_and_the_changes_counted() -> None:
    card = _card(_hourly([HALL_5, HALL_5, HALL_2, ATTIC_5]))
    text = " ".join(card.text.split())
    assert "Channel and access point, last 1 day: 2 changes" in text
    assert "Channel 60 5 GHz, access point ap-hall, 50% of the time" in text
    assert "Channel 6 2.4 GHz, access point ap-hall, 25% of the time" in text
    lanes = _charts(card)[3:]
    widths = [
        [(cell.attrs["width"], _fill(cell, lane.own("tr")[0])) for cell in lane.own("tr")[0].own("td")]
        for lane in lanes
    ]
    assert widths == [
        [("50.0%", "#2370cd"), ("50.0%", TRACK)],
        [("50.0%", TRACK), ("25.0%", "#84b9f3"), ("25.0%", TRACK)],
        [("75.0%", TRACK), ("25.0%", "#00a888")],
    ]


def test_a_speaker_on_one_radio_gets_a_line_instead_of_a_lane() -> None:
    card = _card(_hourly([HALL_5]))
    assert "no changes" in card.text
    assert "Channel 60 (5 GHz, ap-hall), all the time it is known" in card.text
    assert len(_charts(card)) == 3


def test_a_radio_has_the_same_colour_in_every_card() -> None:
    report = report_of({A: _hourly([HALL_2, ATTIC_5]), B: _hourly([ATTIC_5, HALL_5], name="Speaker B")})
    fills = [
        [cell.fill for lane in _charts(card)[3:] for cell in lane.all("td") if cell.fill]
        for card in _cards(_page(report))[2:]
    ]
    assert sorted(fills) == [["#00a888", "#2370cd"], ["#84b9f3", "#00a888"]]


def test_a_radio_without_a_name_is_shown_by_its_last_byte() -> None:
    assert "Channel 60 (5 GHz, ..1c)" in _card(_hourly([HALL_5]), access_points={}).text


def test_past_six_radios_the_least_used_are_counted() -> None:
    radios = [Link(f"00:00:5e:00:53:{index:02x}", 5180) for index in range(8)]
    card = _card(_hourly(radios))
    assert len(_charts(card)[3:]) == 6
    assert "2 more radios, used less." in card.text


# --- what happened ------------------------------------------------------------------------------


def _happened(card: Element) -> list[str]:
    said: list[str] = []
    for div in card.all("div"):
        lines = [""]
        for child in div.children:
            if isinstance(child, Element) and child.tag == "br":
                lines.append("")
            else:
                lines[-1] += child if isinstance(child, str) else child.text
        said += [" ".join(line.split()) for line in lines]
    return said[said.index("What happened") + 1 :]


def test_a_day_tells_its_spells_and_changes_in_order_and_names_what_changed() -> None:
    seen = [
        reading(at("01:00")), lost(at("02:00")), silent(at("02:05")), lost(at("02:14")), reading(at("02:20")),
        reading(at("03:00"), link=ATTIC_5), reading(at("04:00"), link=HALL_2),
        reading(at("05:00"), link=HALL_2, reachable=False),
        reading(at("06:00"), outcome=SshOutcome.REFUSED, link=None, error="ssh refused <b>"),
    ]  # fmt: skip
    assert _happened(_card(seen)) == [
        "Friday 4 December",
        "\u00d7 02:00 to 02:14: no Wi-Fi for 2 min, on Wi-Fi but no answer for 1 min",
        "\u21c4 03:00: changed access point, ap-hall to ap-attic; still channel 60",
        "\u21c4 04:00: changed from channel 60 (5 GHz, ap-attic) to channel 6 (2.4 GHz, ap-hall)",
        "! 05:00: on Wi-Fi but no answer for 1 min",
        "? 06:00: no ssh login, ssh refused <b>",
    ]


def test_three_changes_a_day_are_told_in_one_line() -> None:
    seen = [reading(at(f"{8 + index:02d}:00"), link=[HALL_5, HALL_2][index % 2]) for index in range(4)]
    assert _happened(_card(seen))[1] == (
        "\u21c4 09:00 to 11:00: 3 changes, between channel 60 (5 GHz, ap-hall) and channel 6 (2.4 GHz, ap-hall)"
    )


def test_a_day_tells_eight_lines_and_counts_the_rest() -> None:
    lines = _happened(_card([lost(at(f"{hour:02d}:00")) for hour in range(11)]))
    assert len(lines) == 1 + 8 + 1
    assert lines[-1] == "+3 more"


def test_the_same_login_error_is_told_once_and_then_pointed_at() -> None:
    before = DAY - timedelta(days=1)
    error = "the host key changed, run: ssh-keygen -R 192.0.2.21"
    seen = [reading(at("08:00", day), outcome=SshOutcome.HOSTKEY, link=None, error=error) for day in (before, DAY)]
    lines = _happened(_card(seen, days=2))
    assert lines[1] == f"? 08:00: no ssh login, {error}"
    assert lines[3] == "? 08:00: no ssh login, as above"


def test_a_quiet_week_says_so() -> None:
    assert "No errors and no change of access point in 7 days." in _card(_hourly([HALL_5]), days=7).text


# --- safe in a mail app -------------------------------------------------------------------------


def _eight(trouble: int, *, days: int = 7) -> WifiReport:
    return troubled_report(range(8), trouble=trouble, days=days, access_points=NAMES)


def test_every_text_reads_on_its_background_in_light_and_dark() -> None:
    page = _page(_eight(50))
    root = read_page(page)
    rules = dark_rules(page)
    assert {"i", "n", "c", "t", "x", "st-card", "st-ink", "st-muted", "st-page"} <= rules.keys()
    light, dark = shown_colours(root, dark={}), shown_colours(root, dark=rules)
    assert len(light) > 12
    assert ("#111111", "#ffffff") in dark
    poor = {pair: round(contrast(*pair), 2) for pair in light | dark if contrast(*pair) < 4.5}
    assert poor == {}


def test_every_colour_a_chart_can_use_reads_with_its_text() -> None:
    marks = [mark.paint for mark in html_wifi_charts.MARKS.values() if mark.paint is not None]
    for paint in (*html_wifi_charts.LEVELS.values(), *html_wifi_charts.LINKS, *marks):
        assert contrast(paint.fill, paint.text) >= 4.5, paint


def test_no_radio_has_a_colour_of_the_signal_or_of_a_mark() -> None:
    signal = {paint.fill for paint in html_wifi_charts.LEVELS.values()}
    marks = {mark.paint.fill for mark in html_wifi_charts.MARKS.values() if mark.paint is not None}
    assert not {paint.fill for paint in html_wifi_charts.LINKS} & (signal | marks)


def test_the_report_fetches_nothing_runs_nothing_and_is_ascii() -> None:
    report = replace(_eight(50), site="M\u00fchle")
    page = _page(report)
    for tag in ("<img", "<svg", "<script", "<link", "url("):
        assert tag not in page
    assert "M&#252;hle" in page
    for module in (html_wifi, html_wifi_charts):
        assert module.__file__ is not None
        assert Path(module.__file__).read_bytes().isascii()


def test_names_from_outside_cannot_add_markup() -> None:
    hostile = '<img src=x onerror="a">'
    seen = [*_hourly([HALL_5, ATTIC_5], name=hostile)]
    names: Mapping[str, str] = {HALL_5.bssid: hostile, ATTIC_5.bssid: hostile}
    page = _page(report_of({A: seen}, access_points=names, site=hostile))
    assert "<img" not in page
    assert list(read_page(page).all("img")) == []


# --- the size of the page -----------------------------------------------------------------------


def _drawn(page: str) -> int:
    return page.count("hour by hour")


def test_a_usual_week_of_eight_speakers_is_told_in_full() -> None:
    page = _page(_eight(2))
    assert len(page.encode()) < PAGE_BYTES
    assert _drawn(page) == 8


def test_a_bad_week_of_eight_speakers_keeps_every_chart_under_the_size() -> None:
    # A tenth of all hours in trouble, of every kind: seventeen a week for each speaker.
    page = _page(_eight(10))
    assert len(page.encode()) < PAGE_BYTES
    assert _drawn(page) == 8


@pytest.mark.parametrize("days", [7, 14])
def test_the_worst_week_stays_under_the_size_and_every_speaker_keeps_a_card(days: int) -> None:
    report = _eight(100, days=days)
    page = _page(report)
    assert len(page.encode()) < PAGE_BYTES
    cards = _cards(page)[2:]
    assert [next(card.all("strong")).text for card in cards] == [speaker.name for speaker in report.speakers]
    drawn = ["hour by hour" in card.text for card in cards]
    # The first ones, which need attention most, keep their charts.
    assert drawn == sorted(drawn, reverse=True)
    assert 3 <= sum(drawn) < 8
    assert "its hours are in the plain text of this mail" in cards[-1].text


def test_beside_a_huge_digest_the_report_gives_way_and_says_how_many_it_left_out() -> None:
    lines = tuple(f"note {index} {'x' * 100}" for index in range(450))
    digest = Document(
        title="t", summary=Summary(site="home"), blocks=(WatchdogNote(lines=lines, trouble=False), Note(("x",)))
    )
    both = with_wifi_report(None, _eight(100)).document
    assert both is not None
    page = render_html(digest.followed_by(both, title="t"), footer=FOOTER)
    assert len(page.encode()) < PAGE_BYTES
    assert "more speakers left out here" in page
    assert "To stop these parts reaching email" in page


def test_a_page_without_a_report_has_no_size_to_keep() -> None:
    document = Document(title="t", summary=Summary(site="home"), blocks=(Note(("x" * PAGE_BYTES,)),))
    assert len(render_html(document, footer=FOOTER)) > PAGE_BYTES
```

Patch `tests/wifi_samples.py`:

```diff
diff --git a/tests/wifi_samples.py b/tests/wifi_samples.py
index 889e717..7f3c778 100644
--- a/tests/wifi_samples.py
+++ b/tests/wifi_samples.py
@@ -2,7 +2,9 @@
 
 from __future__ import annotations
 
+from dataclasses import replace
 from datetime import date, datetime
+from hashlib import sha256
 from typing import TYPE_CHECKING, Any
 from zoneinfo import ZoneInfo
 
@@ -18,7 +20,7 @@ from soundtouch_watchdog.domain.wifi_report import (
 )
 
 if TYPE_CHECKING:
-    from collections.abc import Iterable, Mapping
+    from collections.abc import Iterable, Iterator, Mapping
 
 VIENNA = ZoneInfo("Europe/Vienna")
 DAY = date(2026, 12, 4)
@@ -85,3 +87,36 @@ def report_of(
         "speakers": ranked([row for row in rows if row is not None]),
     }
     return WifiReport(**{**fields, **changed})
+
+
+def _die(sides: int, *throw: int) -> int:
+    """A number below ``sides`` that looks random and is the same in every run."""
+    return int.from_bytes(sha256(repr(throw).encode()).digest()[:4]) % sides
+
+
+def troubled(speaker: int, *, trouble: int, days: int = 7, every_s: int = 300) -> Iterator[Reading]:
+    """Days in which ``trouble`` per cent of the hours hold a dropout, a silence, a move, a refused login or nothing."""
+    windows = day_windows(DAY, days=days, tz=VIENNA)
+    links = [HALL_5, HALL_2, ATTIC_5, Link(f"00:00:5e:00:53:{speaker:02x}", 5180)]
+    name, link = f"Speaker {speaker} beside the long shelf", links[speaker % 3]
+    for hour in range(windows[0].start, windows[-1].end, 3600):
+        what = _die(5, speaker, hour, 1) if _die(100, speaker, hour, 2) < trouble else 5
+        link = links[_die(4, speaker, hour, 3)] if what == 2 else link
+        for ts in range(hour, hour + 3600, every_s):
+            dbm = -58 - speaker - _die(5, speaker, hour // 21600, 4) - _die(4, speaker, ts, 5)
+            seen = reading(ts, name=name, link=link, signal_dbm=dbm)
+            if what == 0 and ts < hour + 1200:
+                yield replace(lost(ts), name=name)
+            elif what == 1 and ts % 1800 == 0:
+                yield replace(seen, reachable=False)
+            elif what == 3:
+                fix = f"the host key changed; run: ssh-keygen -f /var/lib/x/known_hosts -R 192.0.2.{speaker}"
+                yield replace(seen, outcome=SshOutcome.HOSTKEY, link=None, signal_dbm=None, error=fix)
+            elif what != 4:
+                yield seen
+
+
+def troubled_report(speakers: Iterable[int], *, trouble: int, days: int = 7, **changed: Any) -> WifiReport:
+    """The report of ``speakers`` with that much trouble."""
+    seen = {f"F0F0000000{index:02d}": troubled(index, trouble=trouble, days=days) for index in speakers}
+    return report_of(seen, days=days, **changed)
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_html_wifi.py`

Expected (measured with the tests alone on the task before):

```text
ERROR tests/test_html_wifi.py
1 error
```

- [ ] **Step 3: Write the code**

Patch `src/soundtouch_watchdog/adapters/notifiers/html_mail.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/notifiers/html_mail.py b/src/soundtouch_watchdog/adapters/notifiers/html_mail.py
index 9747344..9582303 100644
--- a/src/soundtouch_watchdog/adapters/notifiers/html_mail.py
+++ b/src/soundtouch_watchdog/adapters/notifiers/html_mail.py
@@ -12,7 +12,7 @@ What it shows: a summary line (each count with an icon and a word, the same word
 preview text an inbox shows), then a "Watchdog" card for the watchdog's own notes and what the
 hourly floor held back, a "Site" card for faults that name no speaker, one card per speaker (its
 faults, recoveries and clock repairs), one card per repaired account (its preset repair), the
-remarks, the first-pass summary, and a footer naming the
+remarks, the first-pass summary, the daily Wi-Fi report (:mod:`.html_wifi`), and a footer naming the
 host, the version and the switches that turn these parts off. A status is a badge with an icon and
 a word (ALERT, OK, WATCHING, DRY RUN) and a bar down the card's edge in the same colour; colour
 never carries the meaning alone.
@@ -40,8 +40,14 @@ from soundtouch_watchdog.domain.mail_document import (
 )
 from soundtouch_watchdog.domain.message_part import MessagePart
 from soundtouch_watchdog.domain.text import plural
+from soundtouch_watchdog.domain.wifi_report import WifiReport
+
+from .html_wifi import wifi_sections
+from .html_wifi_charts import WIFI_STYLE
 
 if TYPE_CHECKING:
+    from collections.abc import Sequence
+
     from soundtouch_watchdog.domain.mail_document import (
         Document,
         Fault,
@@ -51,7 +57,10 @@ if TYPE_CHECKING:
         Summary,
     )
 
-__all__ = ["MailFooter", "render_html"]
+__all__ = ["PAGE_BYTES", "MailFooter", "render_html"]
+
+#: The size a page with a Wi-Fi report keeps under, well below where Gmail cuts one off (:mod:`.html_wifi`).
+PAGE_BYTES = 80_000
 
 _FONT = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
 _INK = "#1f1e1c"
@@ -79,6 +88,7 @@ _STYLE = (
     ".st-card{background:#262624 !important;}"
     ".st-ink{color:#e8e6e1 !important;}"
     ".st-muted{color:#a8a59e !important;}"
+    f"{WIFI_STYLE}"
     "}"
 )
 
@@ -165,8 +175,24 @@ def render_html(document: Document, *, footer: MailFooter) -> str:
     sections = [_summary_line(document.summary), *(_card(card) for card in _cards(document))]
     sections += [_remark(line) for block in document.blocks if isinstance(block, Note) for line in block.lines]
     sections += [_first_pass_card(b) for b in document.blocks if isinstance(b, FirstPassSummary)]
-    sections.append(_footer(document, footer))
-    return _page(document.title, _preview(document.summary), "".join(_row(section) for section in sections))
+    rows = [_row(section) for section in [*sections, _footer(document, footer)]]
+    rows[-1:-1] = _wifi_rows(document, taken=len(_whole_page(document, rows).encode()))
+    return _whole_page(document, rows)
+
+
+def _whole_page(document: Document, rows: Sequence[str]) -> str:
+    return _page(document.title, _preview(document.summary), "".join(rows))
+
+
+def _wifi_rows(document: Document, *, taken: int) -> list[str]:
+    # The report gets what the rest of the page leaves; a page without one has no size to keep.
+    reports = [block for block in document.blocks if isinstance(block, WifiReport)]
+    return [
+        _row(section)
+        for report in reports
+        # The summary, the legend and the line for speakers left out are sections besides the speakers'.
+        for section in wifi_sections(report, room=PAGE_BYTES - taken - len(_row("")) * (len(report.speakers) + 3))
+    ]
 
 
 def _page(title: str, preview: str, rows: str) -> str:
@@ -219,7 +245,7 @@ def _preview(summary: Summary) -> str:
 
 def _summary_line(summary: Summary) -> str:
     items = [
-        f'<span style="color:{colour};font-weight:bold;">{icon}</span> {escape(words)}'
+        f'<span{_dark(colour)} style="color:{colour};font-weight:bold;">{icon}</span> {escape(words)}'
         for icon, words, colour in _summary_items(summary)
     ]
     items.append(f"site {escape(summary.site)}")
@@ -229,6 +255,11 @@ def _summary_line(summary: Summary) -> str:
     )
 
 
+def _dark(colour: str) -> str:
+    # The neutral grey is too dark for the dark page; the class lightens it there.
+    return ' class="st-muted"' if colour == _NEUTRAL else ""
+
+
 def _cards(document: Document) -> list[tuple[_Card, _Status]]:
     # The watchdog's own notes and the floor's held-back note, in the order the text tells them.
     watchdog = [block for block in document.blocks if isinstance(block, (WatchdogNote, HeldNote))]
```

Create `src/soundtouch_watchdog/adapters/notifiers/html_wifi.py`:

```python
"""The daily Wi-Fi report as cards of an HTML mail: a summary, a legend, and a card per speaker.

What a card shows is drawn by :mod:`.html_wifi_charts`; here are its words, and how much of it fits.
Gmail cuts a page off at about 100 KB of HTML and hides the rest behind a link, the footer with it:
Google names no figure, tests found the cut at 99.5 to 100.2 KB
(https://github.com/hteumeuleu/email-bugs/issues/41) and a mail test service advises staying under
80 KB. So a report too big for its room says less, step by step: fewer events a day and coarser
lanes first, then no charts for the healthiest speakers, with a line that says so. The plain text
beside it always holds every figure.
"""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING, Final

from soundtouch_watchdog.domain.text import plural
from soundtouch_watchdog.domain.wifi_report import OTHER_LINKS, HourState, SignalLevel, coarser_runs

from .html_wifi_charts import (
    CARD,
    CHANGE_CHIP,
    DAY_NAMES,
    FONT,
    INK,
    LEVELS,
    MARKS,
    MUTED,
    Paint,
    chip,
    lane_table,
    link_paints,
    window_grid,
    yesterday_chart,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from soundtouch_watchdog.domain.wifi_report import (
        DayRow,
        Link,
        LinkChange,
        LinkRun,
        Span,
        SpeakerReport,
        WifiReport,
    )

__all__ = ["wifi_sections"]

#: What to leave out step by step: events told per day, and stretches in a speaker's lanes.
_DETAIL: Final = ((8, 48), (4, 32), (2, 21), (1, 14), (0, 14))
_LANES = 6
_MANY_CHANGES = 3
_RADIOS_NAMED = 3
_MONTHS: Final = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
_WEAK = Paint("#a84a00", "#ffffff")
_FINE = Paint("#087f08", "#ffffff")
_UNKNOWN = Paint(MUTED, "#ffffff")
_CARD_OPEN = (
    "<table role=presentation class=st-card width=100% cellpadding=0 cellspacing=0 "
    f'style="table-layout:fixed;background:{CARD};border-radius:6px;"><tr>'
    f'<td class="st-body st-ink" style="padding:14px;font-family:{FONT};font-size:15px;line-height:1.45;'
    f'color:{INK};word-break:break-word;overflow-wrap:anywhere;">'
)
_CARD_CLOSE = "</td></tr></table>"


def wifi_sections(report: WifiReport, *, room: int) -> list[str]:
    """The report's sections in page order, as much of them as ``room`` holds.

    Args:
        report: The report.
        room: The bytes of markup left for it. The summary and the legend are given whatever it is.

    Returns:
        Markup in ASCII, one item per section.
    """
    head = [_ascii(_summary_card(report)), _ascii(_legend(report))]
    return head + _fitting_cards(report, room=room - sum(map(len, head)))


def _fitting_cards(report: WifiReport, *, room: int) -> list[str]:
    cards: list[str] = []
    for events, stretches in _DETAIL:
        cards = [_ascii(_speaker_card(s, report, events=events, stretches=stretches)) for s in report.speakers]
        if sum(map(len, cards)) <= room:
            return cards
    # The healthiest come last, so theirs are the first charts to go.
    for index in range(len(cards) - 1, -1, -1):
        cards[index] = _ascii(_short_card(report.speakers[index], report))
        if sum(map(len, cards)) <= room:
            return cards
    while cards and sum(map(len, cards)) + len(_left_out(1)) > room:
        cards.pop()
    return [*cards, _left_out(len(report.speakers) - len(cards))]


def _ascii(markup: str) -> str:
    # One byte per character, so its length is its size, and nothing outside ASCII for a mail app.
    return markup.encode("ascii", "xmlcharrefreplace").decode("ascii")


def _left_out(speakers: int) -> str:
    words = f"{plural(speakers, 'more speaker')} left out here, to keep this mail small enough for every mail app"
    return f"{_CARD_OPEN}{words}: the plain text of this mail has their figures.{_CARD_CLOSE}"


def _short_card(speaker: SpeakerReport, report: WifiReport) -> str:
    changes = plural(speaker.change_count, "change")
    words = f"{changes} of channel or access point. No charts here, to keep this mail small enough for every mail app"
    return (
        f"{_CARD_OPEN}{_title(speaker, report)}{_figures(speaker, report)}<br>"
        f"{_muted(f'{words}: its hours are in the plain text of this mail.')}{_CARD_CLOSE}"
    )


def _muted(markup: str) -> str:
    return f"<span class=st-muted style=color:{MUTED}>{markup}</span>"


def _swatch(day: DayRow, report: WifiReport) -> str:
    unknown = MARKS[HourState.NO_LOGIN if day.samples else HourState.NO_SAMPLES]
    if day.median_dbm is None and unknown.paint is not None:
        return chip(unknown.glyph, unknown.paint)
    return chip("", LEVELS[_level(day, report)])


def _level(day: DayRow, report: WifiReport) -> SignalLevel:
    return SignalLevel.VERY_WEAK if day.median_dbm is None else report.limits.level(day.median_dbm)


def _signal_words(day: DayRow, report: WifiReport) -> str:
    if day.median_dbm is None:
        return "signal unknown" if day.samples else "no samples"
    return f"{day.median_dbm} dBm, {_level(day, report)}"


def _summary_card(report: WifiReport) -> str:
    rows = "".join(_summary_row(speaker, report) for speaker in report.speakers)
    none = "" if rows else "<br>No sample was recorded in these days: is Wi-Fi sampling running?"
    return (
        f"{_CARD_OPEN}<strong class=st-title style=font-size:20px>Wi-Fi report, {escape(report.site)}</strong><br>"
        f"{_muted(_long_day(report.day))}{none}"
        f'<table role=presentation class=i width=100% cellpadding=3 cellspacing=0 style="font-family:{FONT};'
        f'font-size:15px;color:{INK};">{rows}</table>{_CARD_CLOSE}'
    )


def _summary_row(speaker: SpeakerReport, report: WifiReport) -> str:
    day = speaker.last_day
    lost = f", <strong>{report.minutes(day.lost)} min lost</strong>" if day.lost else ""
    return (
        f"<tr><td>{_swatch(day, report)}&nbsp; <strong>{escape(speaker.name)}</strong></td>"
        f"<td align=right>{_signal_words(day, report)}{lost}</td></tr>"
    )


def _legend(report: WifiReport) -> str:
    limits = report.limits
    ranges = {
        SignalLevel.GOOD: f"{limits.good} or better",
        SignalLevel.FAIR: f"{limits.good - 1} to {limits.fair}",
        SignalLevel.WEAK: f"{limits.fair - 1} to {limits.weak}",
        SignalLevel.VERY_WEAK: f"{limits.weak - 1} or worse",
    }
    levels = [f"{chip('', LEVELS[level])} {level} {_muted(words)}" for level, words in ranges.items()]
    marks = [
        f"{chip(mark.glyph, mark.paint or LEVELS[SignalLevel.FAIR])} {mark.words}"
        for mark in MARKS.values()
        if mark.glyph
    ]
    items = ["".join(f'<span style="display:inline-block;margin:0 12px 4px 0;">{i}</span>' for i in part)
             for part in (levels, marks)]  # fmt: skip
    return (
        f"{_CARD_OPEN}<strong>How to read the colours</strong> (signal in dBm, closer to 0 is stronger)<br>"
        f"{'<br>'.join(items)}{_CARD_CLOSE}"
    )


def _speaker_card(speaker: SpeakerReport, report: WifiReport, *, events: int, stretches: int) -> str:
    day, paints = speaker.last_day, link_paints(report)
    days = plural(len(report.windows), "day")
    changes = plural(speaker.change_count, "change") if speaker.change_count else "no changes"
    runs = coarser_runs(speaker, limit=max(stretches, len(report.windows)))
    return (
        f"{_CARD_OPEN}{_title(speaker, report)}{_figures(speaker, report)}"
        f"{_heading(f'Yesterday, {_long_day(day.window.day)}')}{yesterday_chart(day, report, paints)}"
        f"{_heading(f'Last {days}, hour by hour')}{window_grid(speaker, report)}"
        f"{_heading(f'Channel and access point, last {days}: {changes}')}{_lanes(runs, report, paints)}"
        f"{_heading('What happened')}{_events(speaker, report, told=events)}{_CARD_CLOSE}"
    )


def _title(speaker: SpeakerReport, report: WifiReport) -> str:
    glyph, words, paint = _badge(speaker.last_day, report)
    lost = " x" if paint.fill == INK else ""
    return (
        "<table role=presentation class=i width=100% cellpadding=0 cellspacing=0 "
        f'style="font-family:{FONT};color:{INK};">'
        f'<tr><td style="font-size:19px;"><strong class=st-title>{escape(speaker.name)}</strong></td>'
        f'<td align=right valign=top width=120><span class="st-badge{lost}" style="display:inline-block;'
        f"background:{paint.fill};color:{paint.text};font-size:12px;font-weight:bold;padding:3px 8px;border-radius:4px;"
        f'white-space:nowrap;">{glyph}{words}</span></td></tr></table>'
    )


def _badge(day: DayRow, report: WifiReport) -> tuple[str, str, Paint]:
    if day.lost:
        return "&#215; ", "DROPOUTS", Paint(INK, "#ffffff")
    if day.median_dbm is None:
        return "", "NO LOGIN" if day.samples else "NO SAMPLES", _UNKNOWN
    if _level(day, report) in (SignalLevel.WEAK, SignalLevel.VERY_WEAK):
        return "", "WEAK SIGNAL", _WEAK
    return "&#10003; ", "OK", _FINE


def _figures(speaker: SpeakerReport, report: WifiReport) -> str:
    day = speaker.last_day
    usual = "" if day.median_dbm is None else f"<strong style=font-size:28px>{day.median_dbm} dBm</strong> "
    words = _signal_words(day, report).rpartition(", ")[2]
    weakest = "" if day.weakest_dbm is None else f"Weakest {day.weakest_dbm} dBm. "
    lost = f"{report.minutes(day.lost)} min yesterday, {report.minutes(speaker.lost)} min in"
    return (
        f"<div>{usual}{_swatch(day, report)} {words}</div>"
        f"{_muted(f'{weakest}No Wi-Fi: {lost} {plural(len(report.windows), "day")}.')}"
    )


def _heading(words: str) -> str:
    return f'<div style="margin:16px 0 4px;font-size:14px;font-weight:bold;">{words}</div>'


def _long_day(day: date) -> str:
    return f"{DAY_NAMES[day.weekday()]} {day.day} {_MONTHS[day.month - 1]}"


def _radio(link: Link, report: WifiReport) -> str:
    if link == OTHER_LINKS:
        return "other channels"
    return f"channel {link.channel} ({link.band}, {escape(report.access_point(link))})"


def _lanes(runs: Sequence[LinkRun], report: WifiReport, paints: Mapping[Link, Paint]) -> str:
    used: dict[Link, int] = {}
    for run in runs:
        if run.link is not None:
            used[run.link] = used.get(run.link, 0) + run.seconds
    if not used:
        return _muted("No access point is known for these days.")
    if len(used) == 1:
        [link] = used
        words = _radio(link, report)
        return f"{chip('', paints[link])} {words[0].upper()}{words[1:]}, all the time it is known"
    shown = sorted(used, key=lambda link: used[link], reverse=True)[:_LANES]
    lanes = "".join(_lane(link, runs, report, paints[link]) for link in used if link in shown)
    more = len(used) - len(shown)
    return f"{lanes}{_day_axis(report)}{_muted(f'{plural(more, "more radio")}, used less.') if more else ''}"


def _lane(link: Link, runs: Sequence[LinkRun], report: WifiReport, paint: Paint) -> str:
    share = round(100 * sum(r.seconds for r in runs if r.link == link) / sum(r.seconds for r in runs))
    name = "Other channels" if link == OTHER_LINKS else f"Channel {link.channel}"
    where = "" if link == OTHER_LINKS else f"{link.band}, access point {escape(report.access_point(link))}, "
    return (
        f'<div style="font-size:13px;margin:6px 0 2px;"><strong>{name}</strong> '
        f"{_muted(f'{where}{share or "under 1"}% of the time')}</div>{lane_table(link, runs, paint)}"
    )


def _day_axis(report: WifiReport) -> str:
    # Past a week the names would run into each other: the day of the month alone says enough.
    short = len(report.windows) > len(DAY_NAMES)
    names = [f"{'' if short else DAY_NAMES[w.day.weekday()][:3] + ' '}{w.day.day}" for w in report.windows]
    return (
        f'<table role=presentation class=st-muted width=100% cellpadding=0 cellspacing=0 style="'
        f'table-layout:fixed;font-family:{FONT};font-size:11px;color:{MUTED};"><tr><td>{"<td>".join(names)}</table>'
    )


def _events(speaker: SpeakerReport, report: WifiReport, *, told: int) -> str:
    days: list[str] = []
    fix_told = ""
    for day in speaker.days[::-1]:
        lines = _day_lines(day, report, same_fix=day.login_error == fix_told)
        fix_told = day.login_error or fix_told
        if lines:
            days.append(_day_events(day, lines, told=told))
    if not days:
        return _muted(f"No errors and no change of access point in {plural(len(report.windows), 'day')}.")
    return "".join(days)


def _day_events(day: DayRow, lines: Sequence[str], *, told: int) -> str:
    changes = day.change_count if day.change_count < _MANY_CHANGES else 1
    more = day.spell_count + changes + (day.login_error is not None) - min(told, len(lines))
    counted = f"<br>{_muted(f'+{more} more')}" if more and told else f": {plural(more, 'event')}" if more else ""
    return (
        f'<div style="margin:6px 0 0;font-size:14px;"><strong>{_long_day(day.window.day)}</strong>'
        f"{''.join(f'<br>{line}' for line in lines[:told])}{counted}</div>"
    )


def _day_lines(day: DayRow, report: WifiReport, *, same_fix: bool) -> list[str]:
    lines = [(spell.ts, _spell(spell, report)) for spell in day.spells]
    if day.change_count >= _MANY_CHANGES:
        lines.append((day.changes[0].ts, _many_changes(day, report)))
    else:
        lines += [(change.ts, _change(change, report)) for change in day.changes]
    if day.login_error is not None:
        why = "as above" if same_fix else escape(day.login_error)
        lines.append((day.login_error_ts, f"{_mark(HourState.NO_LOGIN)} {day.login_error_at}: no ssh login, {why}"))
    return [words for _, words in sorted(lines)]


def _mark(state: HourState) -> str:
    return chip(MARKS[state].glyph, MARKS[state].paint or CHANGE_CHIP)


def _spell(spell: Span, report: WifiReport) -> str:
    until = "" if spell.start == spell.end else f" to {spell.end}"
    what = [f"no Wi-Fi for {report.minutes(spell.lost)} min"] if spell.lost else []
    what += [f"on Wi-Fi but no answer for {report.minutes(spell.silent)} min"] if spell.silent else []
    return f"{_mark(HourState.LOST if spell.lost else HourState.SILENT)} {spell.start}{until}: {', '.join(what)}"


def _change(change: LinkChange, report: WifiReport) -> str:
    before, after = change.before, change.after
    if before.freq_mhz == after.freq_mhz:
        names = f"{escape(report.access_point(before))} to {escape(report.access_point(after))}"
        words = f"changed access point, {names}; still channel {after.channel}"
    else:
        words = f"changed from {_radio(before, report)} to {_radio(after, report)}"
    return f"{_mark(HourState.CHANGED)} {change.at}: {words}"


def _many_changes(day: DayRow, report: WifiReport) -> str:
    named = [_radio(share.link, report) for share in day.links[:_RADIOS_NAMED]]
    more = len(day.links) - len(named)
    among = " and ".join([*named, *([f"{more} more"] if more else [])])
    when = f"{day.changes[0].at} to {day.last_change_at}"
    return f"{_mark(HourState.CHANGED)} {when}: {day.change_count} changes, between {among}"
```

Create `src/soundtouch_watchdog/adapters/notifiers/html_wifi_charts.py`:

```python
"""The daily Wi-Fi report's charts as tables: colours and marks, no image, no SVG, no script.

A mail holds up to eight speakers over fourteen days, and Gmail cuts off a page of about 100 KB
(:mod:`.html_wifi`), so the markup here is lean on purpose: attributes without quotes, the optional
end tags of rows and cells left out, and a row painted once in its commonest colour, so that only
the cells that differ name one. Every colour sits in an attribute or an inline style; the classes
only add the dark variant.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from html import escape
from itertools import groupby, pairwise
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from soundtouch_watchdog.domain.text import clip
from soundtouch_watchdog.domain.wifi_report import HourState, SignalLevel, by_clock_hour

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from soundtouch_watchdog.domain.wifi_report import (
        DayRow,
        HourCell,
        Link,
        LinkRun,
        SpeakerReport,
        WifiReport,
    )

__all__ = [
    "CARD",
    "CHANGE_CHIP",
    "DAY_NAMES",
    "FONT",
    "INK",
    "LEVELS",
    "LINKS",
    "MARKS",
    "MUTED",
    "WIFI_STYLE",
    "Mark",
    "Paint",
    "chip",
    "lane_table",
    "link_paints",
    "window_grid",
    "yesterday_chart",
]

FONT = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
INK = "#1f1e1c"
MUTED = "#6b6963"
CARD = "#fbfbfa"
_TRACK = "#efede8"
_WHITE = "#fff"
_BLACK = "#000"
#: English like every other word of a mail: strftime would follow the host's locale.
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass(frozen=True, slots=True)
class Paint:
    """A fill and the colour text on it is written in, which has to reach 4.5:1.

    Attributes:
        fill: The background.
        text: The text on it.
    """

    fill: str
    text: str


@dataclass(frozen=True, slots=True)
class Mark:
    """What a cell shows for an hour that was not simply fine.

    Attributes:
        glyph: The mark, as a character reference or ASCII.
        paint: Its colours; ``None`` to sit on the colour of the hour's signal.
        words: What it means, as the legend says it.
    """

    glyph: str
    paint: Paint | None
    words: str


#: One colour per signal level; black reads better than white on the first three.
LEVELS: Final[Mapping[SignalLevel, Paint]] = MappingProxyType(
    {
        SignalLevel.GOOD: Paint("#1f8a3b", _BLACK),
        SignalLevel.FAIR: Paint("#f5c02c", _BLACK),
        SignalLevel.WEAK: Paint("#ee7420", _BLACK),
        SignalLevel.VERY_WEAK: Paint("#b3202a", _WHITE),
    }
)
MARKS: Final[Mapping[HourState, Mark]] = MappingProxyType(
    {
        HourState.LOST: Mark("&#215;", Paint(INK, _WHITE), "no Wi-Fi"),
        HourState.SILENT: Mark("!", Paint("#6a4ce2", _WHITE), "on Wi-Fi, no answer"),
        HourState.CHANGED: Mark("&#8644;", None, "changed channel or access point"),
        HourState.NO_LOGIN: Mark("?", Paint("#9c9890", _BLACK), "no ssh login, signal unknown"),
        HourState.OK: Mark("", None, "fine"),
        HourState.NO_SAMPLES: Mark("&#8211;", Paint("#e6e4df", _BLACK), "no samples"),
    }
)
_NO_READING = Paint("#e6e4df", _BLACK)
#: The radios' colours, none of them one of the signal's; a seventh radio starts again at the first.
LINKS: Final = (
    Paint("#2370cd", _WHITE),
    Paint("#84b9f3", _BLACK),
    Paint("#00a888", _BLACK),
    Paint("#b9b5ac", _BLACK),
    Paint("#b3459a", _WHITE),
    Paint("#56697a", _WHITE),
)
CHANGE_CHIP = LINKS[0]
#: The dark variant: ``x`` is the no-Wi-Fi mark (black would vanish), ``t`` a chart's empty part.
WIFI_STYLE = (
    ".i{color:#e8e6e1 !important;}"
    ".m{color:#a8a59e !important;}"
    ".n{background:#262624 !important;color:#a8a59e !important;}"
    ".c{background:#262624 !important;color:#e8e6e1 !important;}"
    ".t{background:#383732 !important;}"
    ".x{background:#ffffff !important;color:#111111 !important;}"
)

_TABLE = "<table role=presentation width=100% cellpadding=0"
_TEXT = f"table-layout:fixed;font-family:{FONT};font-size:11px;line-height:14px;text-align:center;"
#: A label inside a row painted in a chart's colour, which has to bring the card's own back.
_NOTE = f"<td class=n bgcolor={CARD} align=left style=color:{MUTED}"
_HOURS = 24
#: A bar's height goes from 1 to 12 steps of 6 px, from -90 dBm to -40 dBm.
_STEPS = 12
_STEP_PX = 6
_BOTTOM_DBM = -90
_SPAN_DB = 50
#: Equal hours in a row needed to write the channel, and the access point too, into their stretch.
_ROOM_FOR_CHANNEL = 3
_ROOM_FOR_NAME = 6
_NAME_CHARS = 14
#: A stretch of a few minutes still shows as a line.
_THINNEST_PERCENT = 0.6


def chip(glyph: str, paint: Paint) -> str:
    """A mark on its colour, as it stands before words.

    Args:
        glyph: The mark; empty for a plain swatch.
        paint: Its colours.
    """
    lost = " class=x" if paint.fill == INK else ""
    return (
        f'<b{lost} style="border-radius:3px;font-size:12px;background:{paint.fill};color:{paint.text}">'
        f"&nbsp;{glyph or '&nbsp;'}&nbsp;</b>"
    )


def link_paints(report: WifiReport) -> Mapping[Link, Paint]:
    """A colour per radio of the report, the same one in every speaker's card."""
    radios = sorted({link for speaker in report.speakers for link in _radios(speaker)})
    return {link: LINKS[index % len(LINKS)] for index, link in enumerate(radios)}


def _radios(speaker: SpeakerReport) -> set[Link]:
    # The lanes may have been thinned hour by hour, and yesterday's row may name a radio they lost.
    hours = {cell.link for day in speaker.days for cell in day.cells if cell.link is not None}
    return hours | set(speaker.links)


def _cell_look(cell: HourCell | None, report: WifiReport) -> tuple[str, Paint] | None:
    """The mark and the colours of one hour; ``None`` for an hour the day did not have."""
    if cell is None:
        return None
    mark = MARKS[cell.state]
    if mark.paint is not None:
        return mark.glyph, mark.paint
    return mark.glyph, _NO_READING if cell.median_dbm is None else LEVELS[report.limits.level(cell.median_dbm)]


def _filled(glyph: str, paint: Paint, *, row: Paint) -> str:
    """A cell that names only what its row does not already say.

    The no-Wi-Fi black turns white in the dark variant, which hangs on the class ``x`` of the row or
    the cell, so a cell never takes that row's text colour for its own.
    """
    if paint.fill == row.fill:
        return f"<td>{glyph}"
    lost = " class=x" if paint.fill == INK else ""
    text = f" style=color:{paint.text}" if glyph and (paint.text != row.text or row.fill == INK) else ""
    return f"<td bgcolor={paint.fill}{lost}{text}>{glyph}"


def window_grid(speaker: SpeakerReport, report: WifiReport) -> str:
    """Every day of the window as a row of hours, the newest first, the day's median at its end."""
    rows = "".join(_grid_row(day, report) for day in speaker.days[::-1])
    return (
        f'{_TABLE} cellspacing=2 style="{_TEXT}font-weight:bold;color:{_BLACK};">'
        f"<colgroup><col width=44><col span=24><col width=26></colgroup>{rows}{_axis()}<td>dBm</table>"
    )


def _grid_row(day: DayRow, report: WifiReport) -> str:
    looks = [_cell_look(cell, report) for cell in by_clock_hour(day.cells)]
    row = Counter(look[1] for look in looks if look is not None).most_common(1)[0][0]
    cells = "".join(f"{_NOTE}>" if look is None else _filled(*look, row=row) for look in looks)
    lost = " class=x" if row.fill == INK else ""
    text = "" if row.text == _BLACK else f" style=color:{row.text}"
    median = "&#8211;" if day.median_dbm is None else day.median_dbm
    return (
        f"<tr height=18 bgcolor={row.fill}{lost}{text}>{_NOTE}>{_short_day(day.window.day)}{cells}"
        f"<td class=c bgcolor={CARD} style=color:{INK}>{median}"
    )


def _short_day(day: date) -> str:
    return f"{DAY_NAMES[day.weekday()][:3]} {day.day}"


def _axis() -> str:
    clock = "".join(f"<td colspan=6>{hour}:00" for hour in range(0, _HOURS, 6))
    return f"<tr class=m align=left style=color:{MUTED}><td>{clock}"


def yesterday_chart(day: DayRow, report: WifiReport, paints: Mapping[Link, Paint]) -> str:
    """One day as 24 columns: the hour's median as a bar, under it its mark and its channel."""
    cells = by_clock_hour(day.cells)
    return (
        f'{_TABLE} cellspacing=0 style="{_TEXT}border-spacing:2px 0;">{_bars(cells, report)}</table>'
        f'{_TABLE} cellspacing=2 class=i style="{_TEXT}color:{INK};white-space:nowrap;">'
        f"<tr height=16>{_label('events')}{''.join(_event(cell) for cell in cells)}"
        f"<tr height=16>{_label('channel')}{_channels(cells, report, paints)}{_axis()}</table>"
    )


def _label(word: str) -> str:
    return f"<td class=m width=44 align=left style=color:{MUTED}>{word}"


def _bars(cells: Sequence[HourCell | None], report: WifiReport) -> str:
    """The bars, drawn from the top: a table row starts wherever a bar does.

    A column is an empty part that spans the rows above its bar and a bar that spans the rest, so
    no cell holds a table of its own.
    """
    bars = [_bar(cell, report) for cell in cells]
    starts = sorted({_STEPS, *(steps for steps, _ in bars if steps)}, reverse=True)
    rows: list[str] = []
    for index, (start, below) in enumerate(pairwise([*starts, 0])):
        parts = "".join(_column_part(steps, fill, starts=starts, index=index) for steps, fill in bars)
        rows.append(f"<tr class=t bgcolor={_TRACK} height={(start - below) * _STEP_PX}>{parts}")
    label = f"{_NOTE} width=44 valign=top rowspan={len(starts)}>strong<br><br><br><br>weak"
    rows[0] = rows[0].replace(">", f">{label}", 1)
    return "".join(rows)


def _bar(cell: HourCell | None, report: WifiReport) -> tuple[int, str]:
    """A bar's height in steps and its colour; height 0 for an hour without a reading."""
    if cell is None or cell.median_dbm is None:
        return 0, _TRACK
    steps = round((cell.median_dbm - _BOTTOM_DBM) * _STEPS / _SPAN_DB)
    return min(max(steps, 1), _STEPS), LEVELS[report.limits.level(cell.median_dbm)].fill


def _column_part(steps: int, fill: str, *, starts: Sequence[int], index: int) -> str:
    if steps == starts[index]:
        return f"<td rowspan={len(starts) - index} bgcolor={fill}>"
    if index:
        return ""
    # A column without a reading is empty all the way down.
    return f"<td rowspan={starts.index(steps) if steps else len(starts)}>"


def _event(cell: HourCell | None) -> str:
    if cell is None:
        return "<td>"
    mark = MARKS[cell.state]
    if mark.paint is None:
        return f"<td>{mark.glyph}"
    lost = " class=x" if cell.state == HourState.LOST else ""
    return f"<td{lost} bgcolor={mark.paint.fill} style=color:{mark.paint.text}><b>{mark.glyph}</b>"


def _channels(cells: Sequence[HourCell | None], report: WifiReport, paints: Mapping[Link, Paint]) -> str:
    links = [None if cell is None else cell.link for cell in cells]
    return "".join(_stretch(link, len(list(same)), report, paints) for link, same in groupby(links))


def _stretch(link: Link | None, hours: int, report: WifiReport, paints: Mapping[Link, Paint]) -> str:
    span = f" colspan={hours}" if hours > 1 else ""
    if link is None:
        return f"<td{span}>&#8211;"
    words = str(link.channel) if hours >= _ROOM_FOR_CHANNEL else ""
    if hours >= _ROOM_FOR_NAME:
        words += f", {escape(clip(report.access_point(link), _NAME_CHARS))}"
    return f"<td{span} bgcolor={paints[link].fill} style=color:{paints[link].text}>{words}"


def lane_table(link: Link, runs: Sequence[LinkRun], paint: Paint) -> str:
    """One radio's lane over the window: coloured while the speaker was on it."""
    total = sum(run.seconds for run in runs)
    parts = [(on, sum(run.seconds for run in same)) for on, same in groupby(runs, key=lambda run: run.link == link)]
    cells = "".join(
        f"<td width={max(seconds * 100 / total, _THINNEST_PERCENT):.1f}%{f' bgcolor={paint.fill}' if on else ''}>"
        for on, seconds in parts
    )
    row = f"<tr class=t height=14 bgcolor={_TRACK}>{cells}"
    return f"{_TABLE} cellspacing=0 style=table-layout:fixed>{row}</table>"
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_html_wifi.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `35 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t5.json`:

```json
{
 "tests": [
  "tests/test_html_wifi.py"
 ],
 "arms": [
  {
   "label": "page without a limit",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "        if sum(map(len, cards)) <= room:\n            return cards\n    # The healthiest",
   "new": "        if True:\n            return cards\n    # The healthiest"
  },
  {
   "label": "short cards from the worst speaker on",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "for index in range(len(cards) - 1, -1, -1):",
   "new": "for index in range(len(cards)):"
  },
  {
   "label": "speakers left out unsaid",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "return [*cards, _left_out(len(report.speakers) - len(cards))]",
   "new": "return cards"
  },
  {
   "label": "a name is not escaped",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "<strong class=st-title>{escape(speaker.name)}</strong></td>",
   "new": "<strong class=st-title>{speaker.name}</strong></td>"
  },
  {
   "label": "a weak signal reads OK",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "if _level(day, report) in (SignalLevel.WEAK, SignalLevel.VERY_WEAK):",
   "new": "if _level(day, report) in (SignalLevel.VERY_WEAK,):"
  },
  {
   "label": "no login reads as no samples",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "\"NO LOGIN\" if day.samples else \"NO SAMPLES\"",
   "new": "\"NO SAMPLES\""
  },
  {
   "label": "many changes listed one by one",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "if day.change_count >= _MANY_CHANGES:",
   "new": "if False:"
  },
  {
   "label": "the same error told every day",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "same_fix=day.login_error == fix_told",
   "new": "same_fix=False"
  },
  {
   "label": "white text on green",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi_charts.py",
   "old": "SignalLevel.GOOD: Paint(\"#1f8a3b\", _BLACK)",
   "new": "SignalLevel.GOOD: Paint(\"#1f8a3b\", _WHITE)"
  },
  {
   "label": "more radios unsaid",
   "file": "src/soundtouch_watchdog/adapters/notifiers/html_wifi.py",
   "old": "more = len(used) - len(shown)",
   "new": "more = 0"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t5.json" --python .venv/bin/python --timeout 120`

Expected: 10 of 10 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(notify): draw the daily Wi-Fi report in the HTML mail` as the one line of `$SCR/t5-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/adapters/notifiers/html_mail.py \
    src/soundtouch_watchdog/adapters/notifiers/html_wifi.py \
    src/soundtouch_watchdog/adapters/notifiers/html_wifi_charts.py \
    tests/mail_page.py \
    tests/test_html_wifi.py \
    tests/wifi_samples.py
git -C "$WT" commit -F "$SCR/t5-msg.txt"
```

### Task 6: Names of access points from the host's own network

No login. The kernel's neighbour table, at most one round of datagrams, and the name service, all on a thread that is given up after 5 s.

**Files:**
- Create: `src/soundtouch_watchdog/domain/access_point.py`
- Create: `src/soundtouch_watchdog/adapters/access_points.py`
- Test: `tests/test_access_points.py` (new)

**Skills:** bitranox:coding-python-network-probe

**Interfaces:**
- Consumes: nothing of the tasks before
- Produces:
  - `Neighbour(ip, mac)`; `owner_of(radio, neighbours) -> Neighbour | None`; `first_label(host) -> str | None`
  - `NetworkNames.look_up(radios, *, near) -> Mapping[str, str]`; `LOOKUP_BUDGET_S = 5.0`

**Out of scope** - do NOT touch, though they look related:
- the systemd unit - its sandbox already allows this (see "Sandbox").

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- a test needs the real network: every source is a field of `NetworkNames`.

- [ ] **Step 1: Write the tests**

Create `tests/test_access_points.py`:

```python
"""Access points named from the neighbour table and the name service."""

from __future__ import annotations

import socket
import time
from threading import Event
from typing import TYPE_CHECKING, NoReturn

import pytest

from soundtouch_watchdog.adapters.access_points import NetworkNames, knock, own_subnet, read_neighbours
from soundtouch_watchdog.domain.access_point import Neighbour, first_label, owner_of

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

RADIO = "00:00:5e:00:53:1f"
ARP_HEAD = "IP address       HW type     Flags       HW address            Mask     Device\n"
ROUTE_HEAD = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
#: 192.0.2.0/24 on eth0 and the default route, as a little-endian host prints them.
ROUTES = f"{ROUTE_HEAD}eth0\t00000000\t010200C0\t0003\t0\t0\t0\t00000000\t0\t0\t0\n" + (
    "eth0\t000200C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
)


def _arp(*rows: tuple[str, str], flags: str = "0x2") -> str:
    return ARP_HEAD + "".join(f"{ip} 0x1 {flags} {mac} * eth0\n" for ip, mac in rows)


# --- the owner of a radio -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lan", "owned"),
    [
        ("00:00:5e:00:53:1f", True),
        ("00:00:5e:00:53:1d", True),
        ("00:00:5e:00:53:1c", False),
        ("00:00:5e:00:53:60", False),
        ("02:00:5e:00:53:1e", True),
        ("04:00:5e:00:53:1e", False),
        ("00:00:5e:00:54:1e", False),
        ("not an address", False),
        ("00:00:5e:00:53", False),
    ],
    ids=["same", "two-below", "three-below", "above", "local-bit", "other-bit", "other-stem", "no-address", "short"],
)
def test_an_access_point_s_lan_address_ends_at_most_two_below_its_radio_s(lan: str, *, owned: bool) -> None:
    neighbour = Neighbour("192.0.2.3", lan)
    assert owner_of(RADIO, [neighbour]) == (neighbour if owned else None)


def test_the_nearest_device_owns_the_radio() -> None:
    near, far = Neighbour("192.0.2.4", "00:00:5e:00:53:1e"), Neighbour("192.0.2.3", "00:00:5e:00:53:1d")
    assert owner_of(RADIO, [far, near]) == near
    assert owner_of(RADIO, [near, far]) == near


def test_two_devices_equally_near_leave_the_radio_without_an_owner() -> None:
    twice = [Neighbour(f"192.0.2.{last}", "00:00:5e:00:53:1d") for last in (3, 4)]
    assert owner_of(RADIO, twice) is None
    # The nearer one is still certain.
    assert owner_of(RADIO, [*twice, Neighbour("192.0.2.5", "00:00:5e:00:53:1e")]) == Neighbour(
        "192.0.2.5", "00:00:5e:00:53:1e"
    )


@pytest.mark.parametrize(
    "host",
    ["", ".example", "ap\x1b[31m.example", "ap\u202e.example", "<b>.example", "a" * 33, "1234", "192.0.2.3", "ap\n"],
)
def test_a_name_that_could_not_be_shown_is_refused(host: str) -> None:
    assert first_label(host) is None


# --- the kernel's tables ------------------------------------------------------------------------


def test_only_devices_whose_address_is_known_are_read() -> None:
    table = _arp(("192.0.2.3", "00:00:5E:00:53:1A")) + "192.0.2.4 0x1 0x0 00:00:5e:00:53:1b * eth0\nshort line\n"
    table += "192.0.2.5 0x1 0x2 00:00:00:00:00:00 * eth0\n192.0.2.6 0x1 zz 00:00:5e:00:53:1b * eth0\n"
    assert list(read_neighbours(table)) == [Neighbour("192.0.2.3", "00:00:5e:00:53:1a")]


@pytest.mark.os_linux
def test_the_subnet_shared_with_a_speaker_is_asked_and_no_other() -> None:
    hosts = own_subnet(ROUTES, ["203.0.113.9", "192.0.2.21"])
    assert (len(hosts), hosts[0], hosts[-1]) == (254, "192.0.2.1", "192.0.2.254")
    assert own_subnet(ROUTES, ["203.0.113.9", "speaker.example", ""]) == ()


def test_a_default_route_without_a_gateway_is_no_network_of_this_host() -> None:
    # As a tunnel or a dial-up line has it: without a gateway, but its empty mask holds every address.
    on_link = f"{ROUTE_HEAD}ppp0\t00000000\t00000000\t0001\t0\t0\t0\t00000000\t0\t0\t0\n"
    assert own_subnet(on_link, ["203.0.113.9"]) == ()


@pytest.mark.os_linux
def test_of_a_wide_network_only_the_speaker_s_24_is_asked() -> None:
    # 198.18.0.0/15
    wide = f"{ROUTE_HEAD}eth0\t000012C6\t00000000\t0001\t0\t0\t0\t0000FEFF\t0\t0\t0\n"
    hosts = own_subnet(wide, ["198.19.7.20"])
    assert (len(hosts), hosts[0], hosts[-1]) == (254, "198.19.7.1", "198.19.7.254")


def test_a_host_without_the_tables_names_nobody(tmp_path: Path) -> None:
    names = NetworkNames(neighbours=tmp_path / "arp", routes=tmp_path / "route", name_of=_never, knock=_never)
    assert names.look_up([RADIO], near=["192.0.2.21"]) == {}


def _never(_: object) -> NoReturn:
    raise AssertionError


# --- the lookup ---------------------------------------------------------------------------------


class _Network:
    """A network whose devices answer once they were knocked at."""

    def __init__(self, tmp_path: Path, *, silent: str = "") -> None:
        self.arp, self.route = tmp_path / "arp", tmp_path / "route"
        self.arp.write_text(_arp(("192.0.2.3", "00:00:5e:00:53:1a")), encoding="ascii")
        self.route.write_text(ROUTES, encoding="ascii")
        self.silent = silent
        self.asked: list[str] = []
        self.steps: list[str] = []

    def knock(self, addresses: Sequence[str]) -> None:
        self.steps.append(f"knock at {len(addresses)}")

    def settle(self, seconds: float) -> None:
        self.steps.append(f"wait {seconds:g}")
        self.arp.write_text(
            _arp(("192.0.2.3", "00:00:5e:00:53:1a"), ("192.0.2.4", "00:00:5e:00:53:1d")), encoding="ascii"
        )

    def name_of(self, ip: str) -> str:
        self.asked.append(ip)
        if ip == self.silent:
            raise OSError
        return {"192.0.2.3": "ap-hall.example", "192.0.2.4": "ap-attic.example"}[ip]

    def names(self, *radios: str) -> dict[str, str]:
        names = NetworkNames(
            neighbours=self.arp, routes=self.route, name_of=self.name_of, knock=self.knock, settle=self.settle
        )
        return dict(names.look_up(radios, near=["192.0.2.21"]))


@pytest.mark.os_linux
def test_a_radio_nobody_owns_yet_makes_the_host_ask_its_subnet_once(tmp_path: Path) -> None:
    network = _Network(tmp_path)
    radios = ("00:00:5e:00:53:1c", "00:00:5e:00:53:1e", "00:00:5e:00:53:1f", "00:00:5e:00:53:99")
    assert network.names(*radios) == dict(zip(radios, ("ap-hall", "ap-attic", "ap-attic"), strict=False))
    assert network.steps == ["knock at 254", "wait 1"]
    # One question per access point, not per radio.
    assert network.asked == ["192.0.2.3", "192.0.2.4"]


def test_known_owners_are_named_without_asking_the_subnet(tmp_path: Path) -> None:
    network = _Network(tmp_path)
    assert network.names("00:00:5e:00:53:1c") == {"00:00:5e:00:53:1c": "ap-hall"}
    assert network.steps == []


def test_an_access_point_the_name_service_does_not_know_is_left_out(tmp_path: Path) -> None:
    network = _Network(tmp_path, silent="192.0.2.3")
    assert network.names("00:00:5e:00:53:1c") == {}


def test_a_name_service_that_hangs_costs_the_budget_and_keeps_what_was_found(tmp_path: Path) -> None:
    network = _Network(tmp_path)
    network.settle(0)
    released = Event()

    def name_of(ip: str) -> str:
        if ip == "192.0.2.4":
            released.wait()
        return "ap-hall.example"

    names = NetworkNames(budget_s=0.2, neighbours=network.arp, routes=network.route, name_of=name_of, knock=_never)
    started = time.monotonic()
    try:
        found = names.look_up(["00:00:5e:00:53:1c", "00:00:5e:00:53:1e"], near=[])
        assert 0.15 <= time.monotonic() - started < 2
    finally:
        released.set()
    assert found == {"00:00:5e:00:53:1c": "ap-hall"}


@pytest.mark.os_linux
def test_a_knock_is_one_datagram_and_an_unreachable_address_does_not_stop_it() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        try:
            listener.bind(("127.0.0.1", 9))
        except PermissionError:
            pytest.skip("the discard port needs root")
        listener.settimeout(5)
        knock(["not an address", "127.0.0.1"])
        assert listener.recv(16) == b"\0"
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_access_points.py`

Expected (measured with the tests alone on the task before):

```text
ERROR tests/test_access_points.py
1 error
```

- [ ] **Step 3: Write the code**

Create `src/soundtouch_watchdog/domain/access_point.py`:

```python
"""Which device on the network a radio address belongs to, and what to call it.

A speaker reports the radio address (BSSID) of its access point, while the network knows the access
point by the address of its LAN port. Makers number the two one after the other, so the owner is
the device whose LAN address differs only in the last byte and stands just below the radio's. How
far below is INFERRED from one site: LAN addresses ending 1a and 1d there own radios ending 1c, and
1e and 1f. Where the rule finds nobody, or two, the report shows the radio's last byte instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["Neighbour", "first_label", "owner_of"]

#: How far above its owner's LAN address a radio's may end: the widest seen at the one site known.
_FARTHEST = 2
#: The bit a maker sets in the first byte of an address it made up from its own.
_LOCAL_BIT = 0x02
_OCTETS = 6
_LABEL = re.compile(r"[A-Za-z0-9_-]{1,32}")


@dataclass(frozen=True, slots=True)
class Neighbour:
    """A device this host has spoken to.

    Attributes:
        ip: Its address.
        mac: The address of its LAN port, six hex pairs in lower case.
    """

    ip: str
    mac: str


def owner_of(radio: str, neighbours: Iterable[Neighbour]) -> Neighbour | None:
    """The device a radio belongs to.

    Args:
        radio: The radio address, six hex pairs in lower case.
        neighbours: The devices to choose from.

    Returns:
        The one whose LAN address equals the radio's but for the last byte (and the local bit of
        the first), nearest at or below it; ``None`` when none is near or two are equally near.

    Examples:
        >>> hall = Neighbour("192.0.2.3", "00:00:5e:00:53:1a")
        >>> attic = Neighbour("192.0.2.4", "00:00:5e:00:53:1d")
        >>> [owner_of(f"00:00:5e:00:53:{last}", [hall, attic]) == attic for last in ("1c", "1e", "1f")]
        [False, True, True]
        >>> owner_of("00:00:5e:00:53:23", [hall, attic]) is None
        True
    """
    wanted = _stem_and_last(radio)
    if wanted is None:
        return None
    near: dict[int, list[Neighbour]] = {}
    for neighbour in neighbours:
        has = _stem_and_last(neighbour.mac)
        if has is not None and has[0] == wanted[0] and 0 <= wanted[1] - has[1] <= _FARTHEST:
            near.setdefault(wanted[1] - has[1], []).append(neighbour)
    nearest = near[min(near)] if near else []
    return nearest[0] if len(nearest) == 1 else None


def _stem_and_last(address: str) -> tuple[bytes, int] | None:
    """The first five bytes without the local bit, and the last one."""
    try:
        octets = bytes.fromhex(address.replace(":", ""))
    except ValueError:
        return None
    if len(octets) != _OCTETS:
        return None
    return bytes([octets[0] & ~_LOCAL_BIT, *octets[1:5]]), octets[5]


def first_label(host: str) -> str | None:
    """The first part of a host name, when it can be shown as an access point's name.

    The name comes from outside, so only letters, digits, ``-`` and ``_`` pass, at most 32 of them,
    with a letter among them: a resolver may answer an address with the address itself.

    Examples:
        >>> first_label("ap-hall.example"), first_label("192.0.2.3"), first_label("ap hall.example")
        ('ap-hall', None, None)
    """
    label = host.partition(".")[0]
    return label if _LABEL.fullmatch(label) and any(char.isalpha() for char in label) else None
```

Create `src/soundtouch_watchdog/adapters/access_points.py`:

```python
"""Names of access points from this host's own network: its neighbour table and the name service.

No login anywhere: the kernel already knows the LAN address of every device this host has spoken to
(``/proc/net/arp``, IPv4), and the name service knows many of those devices by name. A device this
host has not spoken to lately is missing from the table, so when a radio finds no owner there, one
empty datagram goes to each address of the speaker's own subnet, at most a /24, and the table is
read once more: the kernel has to ask for each address before it can send.

Every step can fail or hang without harm: the work runs on a thread of its own that is given up
after a fixed time, and what it found by then counts.
"""

from __future__ import annotations

import contextlib
import socket
import sys
import time
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from typing import TYPE_CHECKING

from ..domain.access_point import Neighbour, first_label, owner_of

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

__all__ = ["LOOKUP_BUDGET_S", "NetworkNames", "knock", "own_subnet", "read_neighbours", "reverse_name"]

#: The longest a lookup may take, the wait for answers included.
LOOKUP_BUDGET_S = 5.0
#: How long devices get to answer before the table is read again.
_SETTLE_S = 1.0
#: The discard port: a device that takes the datagram throws it away.
_DISCARD = 9
_WIDEST_PREFIX = 24
_COMPLETE = 0x2
_NO_ADDRESS = "00:00:00:00:00:00"


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkNames:
    """Looks access points up on this host's network.

    Attributes:
        budget_s: The longest one lookup may take.
        neighbours: The kernel's neighbour table; a host without one names nobody.
        routes: The kernel's IPv4 routes.
        name_of: The name service: the host name of an address; raises ``OSError`` without one.
        knock: Makes the kernel ask for the addresses given.
        settle: Waits for the answers.
    """

    budget_s: float = LOOKUP_BUDGET_S
    neighbours: Path = Path("/proc/net/arp")
    routes: Path = Path("/proc/net/route")
    name_of: Callable[[str], str] | None = None
    knock: Callable[[Sequence[str]], None] | None = None
    settle: Callable[[float], None] = time.sleep

    def look_up(self, radios: Collection[str], *, near: Collection[str]) -> Mapping[str, str]:
        """The names of the access points these radio addresses belong to.

        Args:
            radios: The radio addresses, in lower case.
            near: Addresses of the speakers, which say which subnet to ask.

        Returns:
            A name per radio address, for those that have one; never an error.
        """
        found: SimpleQueue[tuple[str, str]] = SimpleQueue()
        worker = Thread(target=self._work, args=(tuple(radios), tuple(near), found), name="access-points", daemon=True)
        worker.start()
        worker.join(self.budget_s)
        return dict(_taken(found))

    def _work(self, radios: Sequence[str], near: Sequence[str], found: SimpleQueue[tuple[str, str]]) -> None:
        owners = self._owners(radios)
        if len(owners) < len(set(radios)):
            subnet = own_subnet(_text(self.routes), near)
            if subnet:
                (self.knock or knock)(subnet)
                self.settle(_SETTLE_S)
                owners = self._owners(radios)
        # An access point has a radio per band: its name is asked for once.
        for ip in dict.fromkeys(owners.values()):
            name = self._name(ip)
            if name is not None:
                for radio in (radio for radio, owner in owners.items() if owner == ip):
                    found.put((radio, name))

    def _owners(self, radios: Sequence[str]) -> dict[str, str]:
        table = tuple(read_neighbours(_text(self.neighbours)))
        owned = {radio: owner_of(radio, table) for radio in radios}
        return {radio: owner.ip for radio, owner in owned.items() if owner is not None}

    def _name(self, ip: str) -> str | None:
        try:
            return first_label((self.name_of or reverse_name)(ip))
        except OSError, UnicodeError:
            return None


def _taken(found: SimpleQueue[tuple[str, str]]) -> Iterator[tuple[str, str]]:
    # A worker given up on may still be adding: take what is there and do not wait.
    with contextlib.suppress(Empty):
        while True:
            yield found.get_nowait()


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return ""


def reverse_name(ip: str) -> str:
    """The host name the name service gives an address.

    Raises:
        OSError: It has none, or could not be asked.
    """
    return socket.gethostbyaddr(ip)[0]


def read_neighbours(table: str) -> Iterator[Neighbour]:
    """The devices of ``/proc/net/arp`` whose LAN address is known.

    Examples:
        >>> table = '''IP address  HW type  Flags  HW address         Mask  Device
        ... 192.0.2.3   0x1      0x2    00:00:5E:00:53:1A  *     eth0
        ... 192.0.2.9   0x1      0x0    00:00:00:00:00:00  *     eth0'''
        >>> list(read_neighbours(table))
        [Neighbour(ip='192.0.2.3', mac='00:00:5e:00:53:1a')]
    """
    for line in table.splitlines()[1:]:
        match line.split():
            case [ip, _, flags, mac, *_] if _number(flags) & _COMPLETE and mac != _NO_ADDRESS:
                yield Neighbour(ip=ip, mac=mac.lower())
            case _:
                pass


def _number(text: str) -> int:
    try:
        return int(text, 16)
    except ValueError:
        return 0


def own_subnet(routes: str, near: Iterable[str]) -> tuple[str, ...]:
    """The addresses of the network this host shares with a speaker, at most the /24 around it.

    Args:
        routes: ``/proc/net/route``.
        near: The speakers' addresses; the first one on a network of this host decides.

    Returns:
        Every host address of it; empty when no speaker is on a network this host is part of.
    """
    networks = tuple(_connected(routes))
    for text in near:
        with contextlib.suppress(ValueError):
            address = IPv4Address(text)
            for network in networks:
                if address in network:
                    around = IPv4Network((address, max(network.prefixlen, _WIDEST_PREFIX)), strict=False)
                    return tuple(str(host) for host in around.hosts())
    return ()


def _connected(routes: str) -> Iterator[IPv4Network]:
    # Columns: Iface Destination Gateway Flags RefCnt Use Metric Mask ...; a network without a
    # gateway is one this host is part of, and one with an empty mask is the default route.
    for line in routes.splitlines()[1:]:
        match line.split():
            case [_, destination, "00000000", _, _, _, _, mask, *_] if _number(mask):
                yield IPv4Network((_address(destination), str(_address(mask))), strict=False)
            case _:
                pass


def _address(text: str) -> IPv4Address:
    # The kernel prints the four bytes as one number in the machine's own byte order.
    return IPv4Address(_number(text).to_bytes(4, sys.byteorder))


def knock(addresses: Sequence[str]) -> None:
    """Send one byte to the discard port of each address, waiting for nothing and nobody."""
    for address in addresses:
        # A socket each: datagrams waiting for an address to answer fill one socket's buffer.
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.settimeout(0)
            sender.sendto(b"\0", (address, _DISCARD))
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_access_points.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `29 passed, 1 skipped`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t6.json`:

```json
{
 "tests": [
  "tests/test_access_points.py"
 ],
 "arms": [
  {
   "label": "a radio three above its owner",
   "file": "src/soundtouch_watchdog/domain/access_point.py",
   "old": "_FARTHEST = 2",
   "new": "_FARTHEST = 3"
  },
  {
   "label": "a radio below its owner",
   "file": "src/soundtouch_watchdog/domain/access_point.py",
   "old": "0 <= wanted[1] - has[1] <= _FARTHEST",
   "new": "abs(wanted[1] - has[1]) <= _FARTHEST"
  },
  {
   "label": "the first of two equally near",
   "file": "src/soundtouch_watchdog/domain/access_point.py",
   "old": "return nearest[0] if len(nearest) == 1 else None",
   "new": "return nearest[0] if nearest else None"
  },
  {
   "label": "the local bit counts",
   "file": "src/soundtouch_watchdog/domain/access_point.py",
   "old": "octets[0] & ~_LOCAL_BIT",
   "new": "octets[0]"
  },
  {
   "label": "an address passes for a name",
   "file": "src/soundtouch_watchdog/domain/access_point.py",
   "old": " and any(char.isalpha() for char in label)",
   "new": ""
  },
  {
   "label": "the lookup is waited for",
   "file": "src/soundtouch_watchdog/adapters/access_points.py",
   "old": "worker.join(self.budget_s)",
   "new": "worker.join(self.budget_s + 3)"
  },
  {
   "label": "knock although every radio has an owner",
   "file": "src/soundtouch_watchdog/adapters/access_points.py",
   "old": "if len(owners) < len(set(radios)):",
   "new": "if True:"
  },
  {
   "label": "incomplete rows counted",
   "file": "src/soundtouch_watchdog/adapters/access_points.py",
   "old": "_number(flags) & _COMPLETE and mac",
   "new": "mac"
  },
  {
   "label": "wider than a /24",
   "file": "src/soundtouch_watchdog/adapters/access_points.py",
   "old": "max(network.prefixlen, _WIDEST_PREFIX)",
   "new": "network.prefixlen"
  },
  {
   "label": "the default route is a network",
   "file": "src/soundtouch_watchdog/adapters/access_points.py",
   "old": "mask, *_] if _number(mask):",
   "new": "mask, *_]:"
  },
  {
   "label": "asked once per band",
   "file": "src/soundtouch_watchdog/adapters/access_points.py",
   "old": "for ip in dict.fromkeys(owners.values()):",
   "new": "for ip in owners.values():"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t6.json" --python .venv/bin/python --timeout 120`

Expected: 11 of 11 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(wifi): name access points from the neighbour table and the name service` as the one line of `$SCR/t6-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/access_point.py \
    src/soundtouch_watchdog/adapters/access_points.py \
    tests/test_access_points.py
git -C "$WT" commit -F "$SCR/t6-msg.txt"
```

### Task 7: When a report is owed, and the day in the state

The rules of the delivery record, and one new key in `state.json`, left out while there is no day.

**Files:**
- Create: `src/soundtouch_watchdog/domain/wifi_report_due.py`
- Modify: `src/soundtouch_watchdog/application/state.py`
- Modify: `src/soundtouch_watchdog/adapters/state/document.py`
- Test: `tests/test_state_store.py`
- Test: `tests/test_wifi_report_due.py` (new)

**Skills:** none

**Interfaces:**
- Consumes: `StoredState`, `StateDocument`
- Produces:
  - `ReportTime(at, tz).due(settled, *, now) -> ReportDue(day, settle)`
  - `StoredState.wifi_reported_day: date | None`; `StoredState.wifi_reported(day, *, after) -> StoredState`

**Out of scope** - do NOT touch, though they look related:
- the state schema's version - it stays, as every optional key before it.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- `StateDocument` no longer leaves out empty keys one by one.

- [ ] **Step 1: Write the tests**

Patch `tests/test_state_store.py`:

```diff
diff --git a/tests/test_state_store.py b/tests/test_state_store.py
index 0236d2b..a24dbd1 100644
--- a/tests/test_state_store.py
+++ b/tests/test_state_store.py
@@ -10,6 +10,7 @@ import tempfile
 import threading
 import typing
 from dataclasses import replace
+from datetime import date
 from pathlib import Path
 from typing import TYPE_CHECKING
 
@@ -209,6 +210,7 @@ def _rich_state() -> StoredState:
         },
         start_floors={"email": MessageFloor(last_sent_at=1650).holding("[home] soundtouch-watchdog: started", at=1710)},
         account_repairs=ACCOUNT_REPAIRS,
+        wifi_reported_day=date(2026, 12, 4),
     )
 
 
@@ -564,10 +566,16 @@ _PREVIOUS_BUILD_KEYS = frozenset(
 
 @pytest.mark.parametrize(
     "state",
-    # No damaged database waits either: its key is written only while one does.
+    # No damaged database waits and no Wi-Fi report was settled: their keys are written only then.
     [
         StoredState.fresh(),
-        replace(_rich_state(), account_repairs=AccountRepairs.empty(), db_corrupt_notice=None, start_floors={}),
+        replace(
+            _rich_state(),
+            account_repairs=AccountRepairs.empty(),
+            db_corrupt_notice=None,
+            start_floors={},
+            wifi_reported_day=None,
+        ),
     ],
     ids=["fresh", "every-other-shape"],
 )
```

Create `tests/test_wifi_report_due.py`:

```python
"""When a daily Wi-Fi report is owed, and the state's record of the last day settled."""

from __future__ import annotations

import dataclasses
import json
from datetime import date, datetime, time
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest

from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.state import StoredState
from soundtouch_watchdog.domain.wifi_report_due import ReportDue, ReportTime

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_agnostic

VIENNA = ZoneInfo("Europe/Vienna")
SEVEN = ReportTime(time(7), VIENNA)
EPOCH = 1_800_000_000


def _at(day: date, clock: str, *, fold: int = 0) -> int:
    hour, minute = (int(part) for part in clock.split(":"))
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=VIENNA, fold=fold).timestamp())


# --- the latest day due ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("clock", "day"),
    [("00:00", 3), ("06:59", 3), ("07:00", 4), ("23:59", 4)],
)
def test_yesterday_is_due_from_the_time_of_day_on(clock: str, day: int) -> None:
    assert SEVEN.latest(_at(date(2026, 12, 5), clock)) == date(2026, 12, day)


def test_a_time_the_clock_skips_is_due_once_the_clock_was_set_forward() -> None:
    # 02:30 does not exist on this day: 01:59 is followed by 03:00.
    early = ReportTime(time(2, 30), VIENNA)
    day = date(2026, 3, 29)
    assert early.latest(_at(day, "01:59")) == date(2026, 3, 27)
    assert early.latest(_at(day, "03:30")) == date(2026, 3, 28)


def test_a_time_that_comes_twice_is_due_from_its_first_coming_on() -> None:
    early = ReportTime(time(2, 30), VIENNA)
    day = date(2026, 10, 25)
    assert early.latest(_at(day, "02:29")) == date(2026, 10, 23)
    assert early.latest(_at(day, "02:30")) == date(2026, 10, 24)
    # The second 02:10 comes after the first 02:30.
    assert early.latest(_at(day, "02:10", fold=1)) == date(2026, 10, 24)


def test_the_host_s_own_zone_is_read_when_none_is_set() -> None:
    now = _at(date(2026, 12, 5), "12:00")
    today = datetime.fromtimestamp(now).astimezone().date()
    assert (today - ReportTime(time(0), None).latest(now)).days == 1


# --- what is owed -------------------------------------------------------------------------------


def test_switched_on_at_nine_the_first_report_comes_the_next_morning() -> None:
    day = date(2026, 12, 5)
    first = SEVEN.due(None, now=_at(day, "09:00"))
    assert first == ReportDue(settle=date(2026, 12, 4))
    assert SEVEN.due(first.settle, now=_at(day, "23:59")) == ReportDue()
    assert SEVEN.due(first.settle, now=_at(date(2026, 12, 6), "07:00")) == ReportDue(day=day)


def test_switched_on_at_six_the_first_report_comes_at_seven_the_same_day() -> None:
    day = date(2026, 12, 5)
    first = SEVEN.due(None, now=_at(day, "06:00"))
    assert first == ReportDue(settle=date(2026, 12, 3))
    assert SEVEN.due(first.settle, now=_at(day, "07:00")) == ReportDue(day=date(2026, 12, 4))


def test_after_days_without_a_report_only_the_latest_is_owed() -> None:
    assert SEVEN.due(date(2026, 12, 1), now=_at(date(2026, 12, 5), "11:00")) == ReportDue(day=date(2026, 12, 4))


def test_a_record_from_a_clock_that_ran_ahead_is_taken_back_without_a_report() -> None:
    now = _at(date(2026, 12, 5), "11:00")
    assert SEVEN.due(date(2027, 6, 1), now=now) == ReportDue(settle=date(2026, 12, 4))


# --- the state ----------------------------------------------------------------------------------


def _saved(tmp_path: Path, state: StoredState) -> tuple[dict[str, object], StoredState]:
    store = FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True)
    with store.lock():
        store.load()
        store.save(state)
        loaded = store.load()
    return json.loads(store.path.read_text(encoding="utf-8")), loaded


def test_a_site_that_never_sampled_writes_no_key(tmp_path: Path) -> None:
    # A release before this one refuses a state file that holds a key it does not know.
    saved, _ = _saved(tmp_path, StoredState.fresh())
    assert "wifi_reported_day" not in saved
    assert saved["schema_version"] == 1


def test_the_settled_day_is_written_as_a_date_and_loads_back(tmp_path: Path) -> None:
    state = dataclasses.replace(StoredState.fresh(), wifi_reported_day=date(2026, 12, 4))
    saved, loaded = _saved(tmp_path, state)
    assert saved["wifi_reported_day"] == "2026-12-04"
    assert loaded == state


@pytest.mark.parametrize("stored", [20_791, 86_400, "2026-12-04T00:00:00", "yesterday"])
def test_a_day_the_watchdog_never_writes_is_a_corrupt_file(tmp_path: Path, stored: object) -> None:
    saved, _ = _saved(tmp_path, StoredState.fresh())
    path = tmp_path / "state" / "state.json"
    path.write_text(json.dumps({**saved, "wifi_reported_day": stored}), encoding="utf-8")
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True)
    with store.lock():
        assert store.load().corrupt_notice is not None


def test_a_day_is_recorded_only_over_the_day_the_pass_read() -> None:
    held = dataclasses.replace(StoredState.fresh(), wifi_reported_day=date(2026, 12, 3))
    assert held.wifi_reported(date(2026, 12, 4), after=date(2026, 12, 3)).wifi_reported_day == date(2026, 12, 4)
    assert held.wifi_reported(date(2026, 12, 4), after=date(2026, 12, 2)) == held
    # Back too: a record from a clock that ran ahead.
    assert held.wifi_reported(date(2026, 12, 1), after=date(2026, 12, 3)).wifi_reported_day == date(2026, 12, 1)
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_state_store.py tests/test_wifi_report_due.py`

Expected (measured with the tests alone on the task before):

```text
ERROR tests/test_state_store.py
ERROR tests/test_state_store.py
ERROR tests/test_state_store.py
ERROR tests/test_state_store.py
ERROR tests/test_state_store.py
ERROR tests/test_state_store.py
... 3 more
9 errors
```

- [ ] **Step 3: Write the code**

Create `src/soundtouch_watchdog/domain/wifi_report_due.py`:

```python
"""When a daily Wi-Fi report is owed, and for which day.

A report covers the complete local days up to yesterday. It is due from ``report_at`` on, and one
delivered report settles its day and every day before it: after days without one, only the latest is
sent. The state keeps the last day settled. Without one (sampling was just switched on), the latest
day already due counts as settled and nothing is sent, so the first report comes at the next
``report_at``. A record ahead of that day was made while the host's clock ran ahead; it is taken
back the same way, or no report would come until the clock caught up with it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

__all__ = ["ReportDue", "ReportTime"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportDue:
    """What a pass owes.

    Attributes:
        day: The day to report, or ``None`` when no report is owed.
        settle: The day to record as settled without a report, or ``None`` to leave the record.
    """

    day: date | None = None
    settle: date | None = None


@dataclass(frozen=True, slots=True)
class ReportTime:
    """The time of day a report is due.

    Attributes:
        at: The time of day.
        tz: The zone it is read in; ``None`` for the host's own.
    """

    at: time
    tz: tzinfo | None

    def latest(self, now: int) -> date:
        """The latest day whose report is due at ``now``: yesterday, or the day before until ``at``.

        Examples:
            >>> from datetime import UTC
            >>> noon = int(datetime(2026, 12, 5, 12, tzinfo=UTC).timestamp())
            >>> str(ReportTime(time(7), UTC).latest(noon)), str(ReportTime(time(13), UTC).latest(noon))
            ('2026-12-04', '2026-12-03')
        """
        today = datetime.fromtimestamp(now, tz=self.tz).date()
        # As a moment, not as a wall time: on the day the clock is set back an hour comes twice.
        opens = datetime.combine(today, self.at, tzinfo=self.tz).timestamp()
        return today - timedelta(days=1 if now >= opens else 2)

    def due(self, settled: date | None, *, now: int) -> ReportDue:
        """What is owed at ``now``.

        Args:
            settled: The last day settled, from the state; ``None`` when none ever was.
            now: Epoch seconds.

        Returns:
            The day to report, or the day to settle without a report, or neither.

        Examples:
            >>> from datetime import UTC
            >>> noon = int(datetime(2026, 12, 5, 12, tzinfo=UTC).timestamp())
            >>> seven = ReportTime(time(7), UTC)
            >>> seven.due(date(2026, 12, 1), now=noon)
            ReportDue(day=datetime.date(2026, 12, 4), settle=None)
            >>> seven.due(None, now=noon)
            ReportDue(day=None, settle=datetime.date(2026, 12, 4))
            >>> seven.due(date(2026, 12, 4), now=noon)
            ReportDue(day=None, settle=None)
        """
        latest = self.latest(now)
        if settled is None or settled > latest:
            return ReportDue(settle=latest)
        return ReportDue(day=latest) if settled < latest else ReportDue()
```

Patch `src/soundtouch_watchdog/application/state.py`:

```diff
diff --git a/src/soundtouch_watchdog/application/state.py b/src/soundtouch_watchdog/application/state.py
index 5048996..cb4ae2e 100644
--- a/src/soundtouch_watchdog/application/state.py
+++ b/src/soundtouch_watchdog/application/state.py
@@ -17,6 +17,7 @@ from ..domain.watch import WatchState
 
 if TYPE_CHECKING:
     from collections.abc import Mapping
+    from datetime import date
     from pathlib import Path
 
     from ..domain.clock_repair import ClockRepairRecord
@@ -235,6 +236,9 @@ class StoredState:
         db_corrupt_notice: A damaged Wi-Fi sample database ``serve``'s start moved aside, which
             the next delivered message must report; cleared like ``corrupt_notice``, by the same
             :meth:`notices_delivered`.
+        wifi_reported_day: The last day whose daily Wi-Fi report is settled
+            (:mod:`~..domain.wifi_report_due`); ``None`` until a pass ran with sampling on. Changed
+            only by :meth:`wifi_reported`.
     """
 
     watch: WatchState
@@ -249,6 +253,7 @@ class StoredState:
     start_floors: Mapping[str, MessageFloor]
     account_repairs: AccountRepairs
     db_corrupt_notice: CorruptNotice | None
+    wifi_reported_day: date | None
 
     def __post_init__(self) -> None:
         """Freeze the mappings: a caller editing its dict afterwards must not change the state."""
@@ -277,6 +282,7 @@ class StoredState:
             start_floors={},
             account_repairs=AccountRepairs.empty(),
             db_corrupt_notice=None,
+            wifi_reported_day=None,
         )
 
     @property
@@ -320,6 +326,26 @@ class StoredState:
             state = dataclasses.replace(state, db_corrupt_notice=None)
         return state
 
+    def wifi_reported(self, day: date, *, after: date | None) -> StoredState:
+        """This state with ``day``'s Wi-Fi report settled, if it still holds the day the pass read.
+
+        Args:
+            day: The day now settled.
+            after: The day the state held when the pass decided.
+
+        Returns:
+            The state with the day recorded, or this state unchanged.
+
+        Examples:
+            >>> from datetime import date
+            >>> state = StoredState.fresh().wifi_reported(date(2026, 12, 4), after=None)
+            >>> state.wifi_reported(date(2026, 12, 5), after=None) == state
+            True
+        """
+        if self.wifi_reported_day != after:
+            return self
+        return dataclasses.replace(self, wifi_reported_day=day)
+
     def first_pass_summary_delivered(self, *, due_since: int) -> StoredState:
         """This state with the first-pass summary settled, if it is the one a message delivered.
 
```

Patch `src/soundtouch_watchdog/adapters/state/document.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/state/document.py b/src/soundtouch_watchdog/adapters/state/document.py
index 4eb6395..233da4b 100644
--- a/src/soundtouch_watchdog/adapters/state/document.py
+++ b/src/soundtouch_watchdog/adapters/state/document.py
@@ -13,10 +13,11 @@ under by a default is schema v2.
 
 from __future__ import annotations
 
+from datetime import date
 from pathlib import Path
 from typing import TYPE_CHECKING, Any, Literal
 
-from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, model_validator
+from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator
 
 from soundtouch_watchdog.application.state import CorruptNotice, FailingPasses, FirstPassSummary, StoredState
 from soundtouch_watchdog.domain.account_repair import (
@@ -381,12 +382,15 @@ class StateDocument(_Stored, frozen=True, extra="forbid"):
     db_corrupt_notice: CorruptNoticeDoc | None = None
     # A file saved before the start message had a floor of its own has none: every start floor is open.
     start_floors: dict[str, MessageFloorDoc] = Field(default_factory=lambda: {})
+    # A file saved before the daily Wi-Fi report existed has none: no day was settled.
+    wifi_reported_day: date | None = None
 
     def saved_form(self) -> dict[str, Any]:
         """The JSON object the state file holds for this document.
 
         ``db_corrupt_notice`` is left out while no damaged database waits to be reported,
-        ``start_floors`` while no notifier was sent or held a start message,
+        ``start_floors`` while no notifier was sent or held a start message, ``wifi_reported_day``
+        while no pass ever ran with Wi-Fi sampling on,
         ``account_repairs`` while it holds nothing, its ``wedges`` while no speaker was pressed,
         its ``presence`` while the short repair keeps none, a record's ``kind`` while it is
         ``account-short`` and its ``not_held`` while it names no speaker, and the ``ahead`` of a
@@ -410,12 +414,24 @@ class StateDocument(_Stored, frozen=True, extra="forbid"):
         left_out: dict[str, Any] = {"db_corrupt_notice": True} if self.db_corrupt_notice is None else {}
         if not self.start_floors:
             left_out["start_floors"] = True
+        if self.wifi_reported_day is None:
+            left_out["wifi_reported_day"] = True
         left_out["clock_repairs"] = {
             device_id: {"ahead"} for device_id, doc in self.clock_repairs.items() if doc.ahead is None
         }
         left_out["account_repairs"] = _repairs_left_out(self.account_repairs)
         return self.model_dump(mode="json", exclude=left_out)
 
+    @field_validator("wifi_reported_day", mode="before")
+    @classmethod
+    def _a_day_as_written(cls, value: object) -> object:
+        # A plain date field also takes a number of days or seconds, which this file never holds.
+        if value is None or isinstance(value, date):
+            return value
+        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
+            raise ValueError('must be a day as "YYYY-MM-DD"')
+        return date.fromisoformat(value)
+
     @model_validator(mode="after")
     def _one_record_per_key(self) -> StateDocument:
         keys = [(key.kind, key.subject) for key in self.keys]
@@ -491,6 +507,7 @@ def document_of(state: StoredState) -> StateDocument:
         account_repairs=_account_repairs_doc(state.account_repairs),
         db_corrupt_notice=_notice_doc(state.db_corrupt_notice),
         start_floors={name: _floor_doc(floor) for name, floor in state.start_floors.items()},
+        wifi_reported_day=state.wifi_reported_day,
     )
 
 
@@ -528,6 +545,7 @@ def state_of(document: StateDocument) -> StoredState:
         start_floors={name: _floor(doc) for name, doc in document.start_floors.items()},
         account_repairs=_account_repairs(document.account_repairs),
         db_corrupt_notice=_notice(document.db_corrupt_notice),
+        wifi_reported_day=document.wifi_reported_day,
     )
 
 
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_state_store.py tests/test_wifi_report_due.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `199 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t7.json`:

```json
{
 "tests": [
  "tests/test_wifi_report_due.py",
  "tests/test_state_store.py"
 ],
 "arms": [
  {
   "label": "due a second late",
   "file": "src/soundtouch_watchdog/domain/wifi_report_due.py",
   "old": "if now >= opens else 2",
   "new": "if now > opens else 2"
  },
  {
   "label": "a first pass sends",
   "file": "src/soundtouch_watchdog/domain/wifi_report_due.py",
   "old": "        if settled is None or settled > latest:\n            return ReportDue(settle=latest)\n",
   "new": "        if settled is None:\n            return ReportDue(day=latest)\n        if settled > latest:\n            return ReportDue(settle=latest)\n"
  },
  {
   "label": "a record ahead stays",
   "file": "src/soundtouch_watchdog/domain/wifi_report_due.py",
   "old": "if settled is None or settled > latest:",
   "new": "if settled is None:"
  },
  {
   "label": "a settled day is sent again",
   "file": "src/soundtouch_watchdog/domain/wifi_report_due.py",
   "old": "return ReportDue(day=latest) if settled < latest else ReportDue()",
   "new": "return ReportDue(day=latest)"
  },
  {
   "label": "a state changed since is overwritten",
   "file": "src/soundtouch_watchdog/application/state.py",
   "old": "if self.wifi_reported_day != after:",
   "new": "if False:"
  },
  {
   "label": "the empty key is written",
   "file": "src/soundtouch_watchdog/adapters/state/document.py",
   "old": "if self.wifi_reported_day is None:\n",
   "new": "if False:\n"
  },
  {
   "label": "a number is taken for a day",
   "file": "src/soundtouch_watchdog/adapters/state/document.py",
   "old": "if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:",
   "new": "if not isinstance(value, str):\n            return value\n        if date.fromisoformat(value).isoformat() != value:"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t7.json" --python .venv/bin/python --timeout 120`

Expected: 7 of 7 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(wifi): decide when a daily report is owed and remember the last day settled` as the one line of `$SCR/t7-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/wifi_report_due.py \
    src/soundtouch_watchdog/application/state.py \
    src/soundtouch_watchdog/adapters/state/document.py \
    tests/test_state_store.py \
    tests/test_wifi_report_due.py
git -C "$WT" commit -F "$SCR/t7-msg.txt"
```

### Task 8: Route the report to the notifiers that carry it

One part for all notifiers together: the first that took it settles the day.

**Files:**
- Modify: `src/soundtouch_watchdog/domain/routing.py`
- Test: `tests/test_routing.py`
- Test: `tests/test_wifi_report_routing.py` (new)

**Skills:** none

**Interfaces:**
- Consumes: `with_wifi_report` (Task 4); `MessagePart.WIFI_REPORT` (Task 1)
- Produces:
  - `with_routed_wifi_report(routed, *, switches, report) -> Routed`; `Routed.wifi_report`, `DueParts.wifi_report`, `Settled.wifi_report: bool`

**Out of scope** - do NOT touch, though they look related:
- the hourly floor - it already treats every message alike.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- `settle` no longer returns one record per pass.

- [ ] **Step 1: Write the tests**

Patch `tests/test_routing.py`:

```diff
diff --git a/tests/test_routing.py b/tests/test_routing.py
index ce0d928..0dbce0b 100644
--- a/tests/test_routing.py
+++ b/tests/test_routing.py
@@ -273,6 +273,7 @@ def _settled(*, alerts: bool = False, recoveries: bool = False, **parts: bool) -
         clock_repairs=frozenset({_REPAIR}) if parts.get("repairs", False) else frozenset(),
         account_repairs=frozenset(),
         complete=True,
+        wifi_report=parts.get("wifi_report", False),
     )
 
 
@@ -289,8 +290,9 @@ def test_a_delivery_that_settled_nothing_settled_nothing_even_when_complete() ->
         _settled(corrupt=True),
         _settled(recovered=True),
         _settled(repairs=True),
+        _settled(wifi_report=True),
     ],
-    ids=["alerts", "recoveries", "first_pass", "corrupt", "recovered", "repairs"],
+    ids=["alerts", "recoveries", "first_pass", "corrupt", "recovered", "repairs", "wifi_report"],
 )
 def test_any_one_settled_part_counts_as_something(settled: Settled) -> None:
     assert settled.anything
```

Create `tests/test_wifi_report_routing.py`:

```python
"""Which notifier gets the daily Wi-Fi report, and what a delivery settles of it."""

from __future__ import annotations

import pytest
from wifi_samples import report_of

from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.routing import (
    DueParts,
    NotifierSwitches,
    Routed,
    settle,
    with_routed_wifi_report,
)

pytestmark = pytest.mark.os_agnostic

ALERT = Message(subject="[home] soundtouch-watchdog: 1 alert", body="An alert.\n", urgent=True)
REPORT = report_of({})
EVERYTHING = NotifierSwitches()
NO_REPORT = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.WIFI_REPORT})


def test_the_report_rides_after_what_the_notifier_is_told_anyway() -> None:
    routed = with_routed_wifi_report(Routed(message=ALERT, corrupt=True), switches=EVERYTHING, report=REPORT)
    assert routed.message is not None
    assert routed.message.subject.startswith(ALERT.subject)
    assert "Wi-Fi 2026-12-04" in routed.message.subject
    assert routed.message.body.startswith(ALERT.body)
    assert routed.message.urgent
    assert routed.wifi_report
    assert routed.corrupt


def test_a_notifier_with_nothing_else_to_say_is_sent_the_report_alone() -> None:
    routed = with_routed_wifi_report(Routed(message=None), switches=EVERYTHING, report=REPORT)
    assert routed.message is not None
    assert not routed.message.urgent
    assert routed.wifi_report


def test_a_notifier_whose_switch_is_off_keeps_its_message_as_it_was() -> None:
    quiet = Routed(message=ALERT)
    assert with_routed_wifi_report(quiet, switches=NO_REPORT, report=REPORT) == quiet


def test_without_a_report_nothing_changes() -> None:
    quiet = Routed(message=None)
    assert with_routed_wifi_report(quiet, switches=EVERYTHING, report=None) == quiet


def test_one_carrier_that_took_it_settles_the_report() -> None:
    routed = {"email": Routed(message=ALERT, wifi_report=True), "ntfy": Routed(message=ALERT, wifi_report=True)}
    settled = settle(routed, taken={"email"}, due=DueParts(wifi_report=True))
    assert settled.wifi_report
    assert settled.complete


def test_a_report_only_the_other_notifier_carried_stays_owed_when_that_one_failed() -> None:
    routed = {"email": Routed(message=ALERT, wifi_report=True), "ntfy": Routed(message=ALERT)}
    settled = settle(routed, taken={"ntfy"}, due=DueParts(wifi_report=True))
    assert not settled.wifi_report
    assert not settled.complete


def test_a_report_due_that_nobody_carried_is_settled_like_any_other_part() -> None:
    settled = settle({"email": Routed(message=ALERT)}, taken={"email"}, due=DueParts(wifi_report=True))
    assert settled.wifi_report


def test_a_report_the_hourly_floor_held_back_stays_owed_and_fails_nothing() -> None:
    routed = {"email": Routed(message=ALERT, wifi_report=True)}
    settled = settle(routed, taken=set(), due=DueParts(wifi_report=True), held={"email"})
    assert not settled.wifi_report
    assert settled.complete
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_routing.py tests/test_wifi_report_routing.py`

Expected (measured with the tests alone on the task before):

```text
ERROR tests/test_routing.py
ERROR tests/test_routing.py
ERROR tests/test_routing.py
ERROR tests/test_routing.py
ERROR tests/test_routing.py
ERROR tests/test_routing.py
... 3 more
9 errors
```

- [ ] **Step 3: Write the code**

Patch `src/soundtouch_watchdog/domain/routing.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/routing.py b/src/soundtouch_watchdog/domain/routing.py
index 033dccd..a696823 100644
--- a/src/soundtouch_watchdog/domain/routing.py
+++ b/src/soundtouch_watchdog/domain/routing.py
@@ -14,6 +14,9 @@ repair's (:mod:`.clock_report`), each named by its attempt (device id, start tim
 account repair's (:mod:`.account_report`), each named by its repair (account, start time), and the
 wedge repair's (:mod:`.wedge_report`), each named by its press (device id, start time), so a
 delivery settles exactly the reports it carried.
+
+The daily Wi-Fi report (:mod:`.wifi_report_message`) comes last, where the ``wifi_report`` switch
+is on. It is one part, not one per speaker: a carrier that took the message settles its day.
 """
 
 from __future__ import annotations
@@ -29,6 +32,7 @@ from .findings import FindingKind
 from .message_part import MessagePart
 from .self_report import SelfNotes, Start, compose_start, with_self_notes
 from .wedge_report import with_wedge_reports
+from .wifi_report_message import with_wifi_report
 
 if TYPE_CHECKING:
     from collections.abc import Callable, Collection, Iterable, Mapping
@@ -40,6 +44,7 @@ if TYPE_CHECKING:
     from .policy import Folded
     from .watch import AlertKey, Baseline
     from .wedge_report import WedgeRepairKey, WedgeReport
+    from .wifi_report import WifiReport
 
 __all__ = [
     "DueParts",
@@ -54,6 +59,7 @@ __all__ = [
     "settle",
     "with_routed_notes",
     "with_routed_repairs",
+    "with_routed_wifi_report",
 ]
 
 
@@ -181,6 +187,7 @@ class Routed:
         clock_repairs: The clock repair reports in it, by attempt.
         account_repairs: The account repair reports in it, by repair.
         wedge_repairs: The wedge repair reports in it, by press.
+        wifi_report: It carries the daily Wi-Fi report.
     """
 
     message: Message | None
@@ -192,6 +199,7 @@ class Routed:
     clock_repairs: tuple[RepairKey, ...] = ()
     account_repairs: tuple[AccountRepairKey, ...] = ()
     wedge_repairs: tuple[WedgeRepairKey, ...] = ()
+    wifi_report: bool = False
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -208,6 +216,7 @@ class DueParts:
         clock_repairs: The owed clock repair reports, by attempt.
         account_repairs: The owed account repair reports, by repair.
         wedge_repairs: The owed wedge repair reports, by press.
+        wifi_report: The daily Wi-Fi report was due.
     """
 
     recoveries: frozenset[AlertKey] = frozenset()
@@ -217,6 +226,7 @@ class DueParts:
     clock_repairs: frozenset[RepairKey] = frozenset()
     account_repairs: frozenset[AccountRepairKey] = frozenset()
     wedge_repairs: frozenset[WedgeRepairKey] = frozenset()
+    wifi_report: bool = False
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -233,6 +243,7 @@ class Settled:
         account_repairs: Account repair reports one carrier took, and those no notifier carries.
         wedge_repairs: Wedge repair reports one carrier took, and those no notifier carries.
         complete: Every part that was sent reached at least one notifier.
+        wifi_report: The daily Wi-Fi report is settled.
     """
 
     alerts: frozenset[AlertKey]
@@ -244,6 +255,7 @@ class Settled:
     account_repairs: frozenset[AccountRepairKey]
     complete: bool
     wedge_repairs: frozenset[WedgeRepairKey] = frozenset()
+    wifi_report: bool = False
 
     @property
     def anything(self) -> bool:
@@ -253,7 +265,7 @@ class Settled:
 
         Returns:
             ``True`` when at least one alert, recovery, first-pass summary, corrupt notice,
-            "passes complete again" or repair report is settled.
+            "passes complete again", repair report or Wi-Fi report is settled.
         """
         return bool(
             self.alerts
@@ -264,6 +276,7 @@ class Settled:
             or self.clock_repairs
             or self.account_repairs
             or self.wedge_repairs
+            or self.wifi_report
         )
 
 
@@ -386,6 +399,22 @@ def with_routed_repairs(
     )
 
 
+def with_routed_wifi_report(routed: Routed, *, switches: NotifierSwitches, report: WifiReport | None) -> Routed:
+    """``routed`` with the daily Wi-Fi report after everything else, where this notifier carries it.
+
+    Args:
+        routed: The notifier's message so far.
+        switches: The notifier's switches.
+        report: The report owed; ``None`` when none is.
+
+    Returns:
+        The notifier's message, and whether the report is in it.
+    """
+    if report is None or not switches.carries(MessagePart.WIFI_REPORT):
+        return routed
+    return replace(routed, message=with_wifi_report(routed.message, report), wifi_report=True)
+
+
 def settle(
     routed: Mapping[str, Routed], *, taken: Collection[str], due: DueParts, held: Collection[str] = ()
 ) -> Settled:
@@ -416,7 +445,9 @@ def settle(
     first_pass = sides.part(lambda r: r.first_pass, was_due=due.first_pass)
     corrupt = sides.part(lambda r: r.corrupt, was_due=due.corrupt)
     recovered = sides.part(lambda r: r.recovered, was_due=due.recovered)
-    parts = (alerts, recoveries, clock_repairs, account_repairs, wedge_repairs, first_pass, corrupt, recovered)
+    wifi_report = sides.part(lambda r: r.wifi_report, was_due=due.wifi_report)
+    keyed = (alerts, recoveries, clock_repairs, account_repairs, wedge_repairs)
+    single = (first_pass, corrupt, recovered, wifi_report)
     return Settled(
         alerts=alerts.settled,
         recoveries=recoveries.settled,
@@ -425,8 +456,9 @@ def settle(
         recovered=recovered.settled,
         clock_repairs=clock_repairs.settled,
         account_repairs=account_repairs.settled,
-        complete=all(part.reached for part in parts),
+        complete=all(part.reached for part in (*keyed, *single)),
         wedge_repairs=wedge_repairs.settled,
+        wifi_report=wifi_report.settled,
     )
 
 
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_routing.py tests/test_wifi_report_routing.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `56 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t8.json`:

```json
{
 "tests": [
  "tests/test_wifi_report_routing.py",
  "tests/test_routing.py"
 ],
 "arms": [
  {
   "label": "sent where the switch is off",
   "file": "src/soundtouch_watchdog/domain/routing.py",
   "old": "if report is None or not switches.carries(MessagePart.WIFI_REPORT):",
   "new": "if report is None:"
  },
  {
   "label": "not marked as carried",
   "file": "src/soundtouch_watchdog/domain/routing.py",
   "old": "message=with_wifi_report(routed.message, report), wifi_report=True)",
   "new": "message=with_wifi_report(routed.message, report))"
  },
  {
   "label": "never due",
   "file": "src/soundtouch_watchdog/domain/routing.py",
   "old": "was_due=due.wifi_report)",
   "new": "was_due=False)"
  },
  {
   "label": "not among the settled",
   "file": "src/soundtouch_watchdog/domain/routing.py",
   "old": "wifi_report=wifi_report.settled,",
   "new": "wifi_report=False,"
  },
  {
   "label": "a pass is complete without it",
   "file": "src/soundtouch_watchdog/domain/routing.py",
   "old": "single = (first_pass, corrupt, recovered, wifi_report)",
   "new": "single = (first_pass, corrupt, recovered)"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t8.json" --python .venv/bin/python --timeout 120`

Expected: 5 of 5 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(notify): route the daily Wi-Fi report to the notifiers that carry it` as the one line of `$SCR/t8-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/routing.py \
    tests/test_routing.py \
    tests/test_wifi_report_routing.py
git -C "$WT" commit -F "$SCR/t8-msg.txt"
```

### Task 9: `serve` builds and sends the report

The report is built after a pass and before its delivery. Everything it needs is passed in, so the tests run a real loop with a fixed clock.

**Files:**
- Modify: `src/soundtouch_watchdog/domain/errors.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Modify: `src/soundtouch_watchdog/application/serve.py`
- Create: `src/soundtouch_watchdog/application/wifi_report.py`
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py`
- Create: `src/soundtouch_watchdog/adapters/memory/access_points.py`
- Modify: `src/soundtouch_watchdog/adapters/memory/serve.py`
- Modify: `src/soundtouch_watchdog/composition/__init__.py`
- Test: `tests/test_serve_wifi_report.py` (new)
- Test: `tests/test_wifi_report_build.py` (new)
- Test: `tests/wifi_samples.py`

**Skills:** none

**Interfaces:**
- Consumes: all of Tasks 1 to 8
- Produces:
  - `build_report(config: WifiReportConfig, ports: WifiReportPorts, *, windows, budget_s=None) -> WifiReport`; `READ_BUDGET_S = 25.0`
  - `WifiReporter.due(settled, *, now)`, `.report(day)`, `.delivered(day)`, `.budget_s`; `WifiOwed`, `WifiSettled`
  - `wifi_report_config(settings) -> WifiReportConfig`; ports `AccessPointNames`, `MakeWifiReporter`; `NamedAccessPoints` in `adapters/memory/access_points.py`

**Out of scope** - do NOT touch, though they look related:
- the sampler - it writes, the report reads.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- a pass's delivery is no longer bounded by `ServeLoop._delivery_s`.

- [ ] **Step 1: Write the tests**

Create `tests/test_serve_wifi_report.py`:

```python
"""``serve`` sends the daily Wi-Fi report with the next pass once it is due, and settles its day in the state.

The loop runs on the real state store in ``tmp_path`` with the serve doubles; its passes run on a
fake clock, one an hour, and the samples come from memory.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

import pytest
from wifi_samples import SPEAKER, StoredSamples, reading

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    MessagesSettings,
    StateSettings,
    WatchdogSettings,
    WifiSettings,
    delivery_budget_s,
    serve_config,
    state_file,
    wifi_report_config,
)
from soundtouch_watchdog.adapters.memory.access_points import NamedAccessPoints
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.wifi_report import WifiReporter, WifiReportPorts
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError
from soundtouch_watchdog.domain.floor import MessageFloor

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.digest import Message

pytestmark = pytest.mark.os_agnostic

HOUR = 3600
TODAY = date(2026, 9, 28)
YESTERDAY = date(2026, 9, 27)


def _utc(day: date, hour: int) -> int:
    return int(datetime(day.year, day.month, day.day, hour, tzinfo=UTC).timestamp())


@dataclass
class Rig:
    """One serve loop on a fake clock, with what it sent about the report and when."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore
    samples: StoredSamples = field(default_factory=StoredSamples)
    timers: RecordingTimers = field(default_factory=RecordingTimers)
    reports: list[tuple[datetime, str]] = field(default_factory=list[tuple[datetime, str]])

    def notifier(self, **changed: Any) -> SpyNotifier:
        """A notifier whose reports are noted with the hour they came."""

        def note(message: Message) -> None:
            if "Wi-Fi 20" in message.subject:
                self.reports.append((datetime.fromtimestamp(self.clock.now(), tz=UTC), message.subject))

        return SpyNotifier("email", on_send=note, **changed)

    def run(self, *, passes: int, notifier: SpyNotifier | None = None, sampling: bool = True) -> SpyNotifier:
        """Run ``passes`` passes, the first one now, one an hour."""
        told = notifier if notifier is not None else self.notifier()
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = WifiReportPorts(open_samples=self.samples, names=None)
        serve_ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=(told,),
            clock=self.clock,
            wifi_report=WifiReporter(wifi_report_config(self.settings), ports) if sampling else None,
        )
        deadline = ProcessDeadline(timers=self.timers, exit_process=_no_exit, monotonic=ManualMonotonic())
        loop = ServeLoop(
            serve_ports, serve_config(self.settings, notifiers=[told.name]), seams=ServeSeams(deadline=deadline)
        )
        loop.run(ClockedStop(self.clock, waits=passes - 1))
        return told

    def keep(self, **changed: Any) -> None:
        """Change the stored state before the loop starts."""
        with self.store.lock():
            self.store.save(dataclasses.replace(self.store.load(), **changed))

    def stored(self) -> StoredState:
        """The state as the loop left it."""
        with self.store.lock():
            return self.store.load()

    @property
    def hours(self) -> list[str]:
        """When each report was sent."""
        return [f"{sent:%d %H}" for sent, _ in self.reports]


def _no_exit(code: int) -> None:
    raise AssertionError(f"the deadline ended the process with {code}")


def _rig(site: FakeSite, tmp_path: Path, *, at: int, min_interval_s: int = 0, **changed: Any) -> Rig:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=HOUR, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=min_interval_s),
        state=StateSettings(directory=str(tmp_path / "state")),
        wifi=WifiSettings(enabled=True),
        **changed,
    )
    clock = FakeClock(at)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    samples = StoredSamples({SPEAKER: [reading(_utc(day, 8)) for day in (YESTERDAY, TODAY)]})
    return Rig(site=site, settings=settings, clock=clock, store=store, samples=samples)


def test_switched_on_at_nine_the_first_report_comes_at_seven_the_next_morning(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 9))
    rig.run(passes=25)
    assert rig.hours == ["29 07"]
    assert "Wi-Fi 2026-09-28: Speaker A lost 0 slow 0" in rig.reports[0][1]
    assert rig.stored().wifi_reported_day == TODAY


def test_switched_on_at_six_the_first_report_comes_at_seven_the_same_morning(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6))
    rig.run(passes=4)
    assert rig.hours == ["28 07"]
    assert "Wi-Fi 2026-09-27" in rig.reports[0][1]


def test_after_two_days_without_serve_one_report_comes_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 9))
    rig.keep(wifi_reported_day=date(2026, 9, 25))
    rig.run(passes=5)
    assert rig.hours == ["28 09"]
    assert "Wi-Fi 2026-09-27" in rig.reports[0][1]


def test_while_sampling_is_off_three_days_owe_nothing_and_leave_the_state_as_it_was(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6))
    rig.run(passes=72, sampling=False)
    assert rig.reports == []
    assert rig.samples.opened == 0
    assert "wifi_reported_day" not in json.loads(rig.store.path.read_text(encoding="utf-8"))


def test_a_report_no_notifier_carries_is_not_built_and_no_day_is_kept(home_site: FakeSite, tmp_path: Path) -> None:
    switched_off = MessagesSettings.model_validate({"email": {"wifi_report": False}})
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), messages=switched_off)
    rig.run(passes=30)
    assert rig.reports == []
    assert rig.samples.opened == 0
    assert rig.stored().wifi_reported_day is None


def test_the_hourly_floor_holds_the_report_and_it_is_built_once(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=3 * HOUR)
    floor = MessageFloor(last_sent_at=_utc(TODAY, 7) - 60)
    rig.keep(wifi_reported_day=date(2026, 9, 26), message_floors={"email": floor})
    rig.run(passes=5)
    # Held at 07, 08 and 09; the floor opens a minute before the pass at 10.
    assert rig.hours == ["28 10"]
    assert rig.samples.opened == 1
    assert rig.stored().wifi_reported_day == YESTERDAY


def test_a_report_the_notifier_failed_to_take_is_sent_again_with_the_next_pass(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    failing = rig.notifier()
    failing.on_send = _failing_from_the_report_on(failing, rig)
    rig.run(passes=3, notifier=failing)
    assert rig.hours == ["28 07", "28 08", "28 09"]
    assert rig.stored().wifi_reported_day == date(2026, 9, 26)


def _failing_from_the_report_on(notifier: SpyNotifier, rig: Rig) -> Any:
    # The start message has to arrive, or serve ends.
    note = notifier.on_send

    def send(message: Message) -> None:
        if note is not None:
            note(message)
        notifier.fails_with = "the mail host is away" if rig.reports else None

    return send


def test_samples_that_cannot_be_read_are_a_warning_and_the_report_comes_once_they_can(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.refuses = WifiStoreError("database is locked", fault=StoreFault.BUSY)

    def readable_from_the_third_open() -> None:
        if rig.samples.opened == 3:
            rig.samples.refuses = None

    rig.samples.on_open = readable_from_the_third_open
    with caplog.at_level(logging.WARNING):
        rig.run(passes=4)
    assert rig.hours == ["28 09"]
    assert sum("stays owed" in record.getMessage() for record in caplog.records) == 1
    assert rig.stored().failing_passes.consecutive == 0


def test_the_deadline_grows_by_the_report_s_budget_before_the_samples_are_read(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    at_open: list[str] = []
    rig.samples.on_open = lambda: at_open.append(rig.timers.events[-1])
    rig.run(passes=1, notifier=rig.notifier(budget_s=60))
    [running] = at_open
    # One wave more for the site's streams; what matters is what was added to the pass's own.
    pass_s = float(rig.timers.events[rig.timers.events.index(running) - 2].rsplit(" ", 1)[-1])
    assert float(running.rsplit(" ", 1)[-1]) - pass_s == 60 + 25


def test_the_settings_budget_covers_what_serve_adds() -> None:
    sampling = WatchdogSettings(wifi=WifiSettings(enabled=True))
    reporter = WifiReporter(
        wifi_report_config(sampling), WifiReportPorts(open_samples=StoredSamples(), names=NamedAccessPoints())
    )
    assert delivery_budget_s(sampling) - delivery_budget_s(WatchdogSettings()) == reporter.budget_s


def test_a_pass_interval_the_report_no_longer_fits_in_is_refused_and_says_why() -> None:
    intervals = Intervals(site_pass_s=380, station_pass_s=86_400, pass_deadline_s=300)
    WatchdogSettings(intervals=intervals)
    with pytest.raises(ValueError, match=r"100 s: .* and 30 s to build the Wi-Fi report while wifi.enabled is on"):
        WatchdogSettings(intervals=intervals, wifi=WifiSettings(enabled=True))


def test_with_sampling_on_serve_is_wired_to_the_report_and_without_it_to_none(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    services = build_testing(site=home_site, now=rig.clock.now(), doubles=ServeDoubles())
    assert services.serve_loop(rig.settings, notifiers=(SpyNotifier("email"),)).ports.wifi_report is not None
    off = rig.settings.model_copy(update={"wifi": WifiSettings()})
    assert services.serve_loop(off, notifiers=(SpyNotifier("email"),)).ports.wifi_report is None
```

Create `tests/test_wifi_report_build.py`:

```python
"""The daily Wi-Fi report built from stored samples, and the day ``serve``'s reporter owes."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from wifi_samples import ATTIC_5, DAY, HALL_2, HALL_5, SPEAKER, VIENNA, StoredSamples, at, reading

from soundtouch_watchdog.adapters.memory.access_points import LookUp, NamedAccessPoints
from soundtouch_watchdog.adapters.memory.site import ManualMonotonic
from soundtouch_watchdog.application.wifi_report import (
    READ_BUDGET_S,
    WifiReportConfig,
    WifiReporter,
    WifiReportPorts,
    build_report,
)
from soundtouch_watchdog.domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    StoreFault,
    WifiReportTooSlowError,
    WifiStoreError,
)
from soundtouch_watchdog.domain.wifi_report import SignalLimits, day_windows
from soundtouch_watchdog.domain.wifi_report_due import ReportDue, ReportTime

if TYPE_CHECKING:
    from collections.abc import Iterator

    from soundtouch_watchdog.domain.wifi_report import Reading, WifiReport

pytestmark = pytest.mark.os_agnostic

NEXT_DAY = date(2026, 12, 5)
OTHER = "F0F000000002"
BUSY = WifiStoreError("database is locked", fault=StoreFault.BUSY)


def _config(**changed: Any) -> WifiReportConfig:
    fields: dict[str, Any] = {
        "site": "home",
        "due": ReportTime(time(7), VIENNA),
        "days": 2,
        "interval_s": 60,
        "limits": SignalLimits(),
    }
    return WifiReportConfig(**{**fields, **changed})


def _built(samples: StoredSamples, *, names: NamedAccessPoints | None = None, **changed: Any) -> WifiReport:
    config = _config(**changed)
    windows = day_windows(DAY, days=config.days, tz=VIENNA)
    return build_report(config, WifiReportPorts(open_samples=samples, names=names), windows=windows)


# --- the build ----------------------------------------------------------------------------------


def test_each_speaker_is_read_over_the_whole_window_and_one_interval_before_it() -> None:
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))], OTHER: [reading(at("08:00"), name="Speaker B")]})
    report = _built(samples)
    first, end = at("00:00", date(2026, 12, 3)), at("00:00", NEXT_DAY)
    assert samples.read == [(first - 60, end), (first - 60, end)]
    assert [speaker.name for speaker in report.speakers] == ["Speaker A", "Speaker B"]
    assert report.day == DAY


def test_a_speaker_without_a_sample_in_the_days_is_left_out() -> None:
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))], OTHER: [reading(at("08:00", date(2026, 11, 20)))]})
    assert [speaker.device_id for speaker in _built(samples).speakers] == [SPEAKER]


def test_a_name_set_by_hand_wins_and_only_the_other_radios_are_looked_up() -> None:
    names = NamedAccessPoints({HALL_5.bssid: "ap-from-dns", HALL_2.bssid: "ap-hall", ATTIC_5.bssid: "ap-attic"})
    samples = StoredSamples(
        {SPEAKER: [reading(at("08:00")), reading(at("08:01"), link=HALL_2), reading(at("08:02"), link=ATTIC_5)]}
    )
    report = _built(samples, names=names, access_points={HALL_5.bssid: "Hall"})
    assert names.asked == [LookUp(radios=(HALL_2.bssid, ATTIC_5.bssid), near=("192.0.2.21",))]
    assert [report.access_point(link) for link in (HALL_5, HALL_2, ATTIC_5)] == ["Hall", "ap-hall", "ap-attic"]


def test_nothing_is_looked_up_when_every_radio_has_a_name_by_hand() -> None:
    names = NamedAccessPoints()
    _built(StoredSamples({SPEAKER: [reading(at("08:00"))]}), names=names, access_points={HALL_5.bssid: "Hall"})
    assert names.asked == []


def test_the_samples_are_closed_before_the_access_points_are_looked_up() -> None:
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))]})
    open_at_look_up: list[bool] = []

    class Watching(NamedAccessPoints):
        def look_up(self, radios: Any, *, near: Any) -> dict[str, str]:
            open_at_look_up.append(samples.is_open)
            return {}

    _built(samples, names=Watching())
    assert open_at_look_up == [False]


def test_a_read_past_its_budget_ends_at_the_next_sample() -> None:
    clock = ManualMonotonic()
    taken: list[int] = []

    def slow() -> Iterator[Reading]:
        for minute in range(1000):
            clock.advance(10)
            taken.append(minute)
            yield reading(at("08:00") + minute * 60)

    class Slow(StoredSamples):
        def readings(self, device_id: str, *, since: int, until: int) -> Iterator[Reading]:
            return slow()

    ports = WifiReportPorts(open_samples=Slow({SPEAKER: ()}), names=None, monotonic=clock)
    with pytest.raises(WifiReportTooSlowError, match=r"longer than 25 s; a smaller report_days"):
        build_report(_config(), ports, windows=day_windows(DAY, days=1, tz=VIENNA), budget_s=25)
    assert taken == [0, 1, 2]


# --- the reporter -------------------------------------------------------------------------------


def _reporter(samples: StoredSamples, *, names: NamedAccessPoints | None = None) -> WifiReporter:
    return WifiReporter(_config(), WifiReportPorts(open_samples=samples, names=names))


def test_a_built_report_is_kept_until_its_day_is_delivered() -> None:
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))]})
    reporter = _reporter(samples)
    assert reporter.report(DAY) is reporter.report(DAY)
    assert samples.opened == 1
    later = reporter.report(NEXT_DAY)
    assert later is not None
    assert later.day == NEXT_DAY
    assert samples.opened == 2


def test_a_delivered_day_whose_record_was_not_written_is_recorded_and_not_sent_again() -> None:
    reporter = _reporter(StoredSamples())
    now, held = at("08:00", NEXT_DAY), date(2026, 12, 3)
    assert reporter.due(held, now=now) == ReportDue(day=DAY)
    reporter.delivered(DAY)
    assert reporter.due(held, now=now) == ReportDue(settle=DAY)
    assert reporter.due(DAY, now=now) == ReportDue()
    assert reporter.due(DAY, now=now + 86_400) == ReportDue(day=NEXT_DAY)


def test_no_database_yet_is_a_report_that_says_so() -> None:
    report = _reporter(StoredSamples(refuses=DatabaseMissingError(Path("/state/watchdog.sqlite")))).report(DAY)
    assert report is not None
    assert not report.sampled
    assert report.day == DAY


@pytest.mark.parametrize(
    "refusal",
    [
        BUSY,
        DatabaseNewerError(Path("/state/watchdog.sqlite"), stored=2, known=1),
        DatabaseOlderError(Path("/state/watchdog.sqlite"), stored=0, known=1),
        SqliteTooOldError((3, 29, 0), floor=(3, 30, 0)),
    ],
    ids=["busy", "newer", "older", "sqlite"],
)
def test_a_database_that_cannot_be_read_gives_no_report_and_one_warning(
    refusal: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    samples = StoredSamples(refuses=refusal)
    reporter = _reporter(samples)
    with caplog.at_level(logging.WARNING):
        assert reporter.report(DAY) is None
        assert reporter.report(DAY) is None
    assert samples.opened == 2
    assert [record.getMessage() for record in caplog.records] == [
        f"the Wi-Fi report for 2026-12-04 could not be built and stays owed: {refusal}"
    ]
    samples.refuses = None
    assert reporter.report(DAY) is not None


def test_a_read_that_takes_too_long_gives_no_report(caplog: pytest.LogCaptureFixture) -> None:
    clock = ManualMonotonic()
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))]})
    ports = WifiReportPorts(open_samples=samples, names=None, monotonic=clock)
    late = WifiReporter(_config(), replace(ports, monotonic=_stepping(clock, READ_BUDGET_S + 1)))
    with caplog.at_level(logging.WARNING):
        assert late.report(DAY) is None
    assert "took longer than 25 s" in caplog.text


def _stepping(clock: ManualMonotonic, step: float) -> Any:
    def read() -> float:
        clock.advance(step)
        return clock()

    return read


def test_the_budget_holds_the_read_and_the_look_up() -> None:
    assert _reporter(StoredSamples()).budget_s == READ_BUDGET_S
    assert _reporter(StoredSamples(), names=NamedAccessPoints(budget_s=5)).budget_s == READ_BUDGET_S + 5
```

Patch `tests/wifi_samples.py`:

```diff
diff --git a/tests/wifi_samples.py b/tests/wifi_samples.py
index 7f3c778..a536c4a 100644
--- a/tests/wifi_samples.py
+++ b/tests/wifi_samples.py
@@ -2,7 +2,8 @@
 
 from __future__ import annotations
 
-from dataclasses import replace
+from contextlib import contextmanager
+from dataclasses import dataclass, field, replace
 from datetime import date, datetime
 from hashlib import sha256
 from typing import TYPE_CHECKING, Any
@@ -20,7 +21,7 @@ from soundtouch_watchdog.domain.wifi_report import (
 )
 
 if TYPE_CHECKING:
-    from collections.abc import Iterable, Iterator, Mapping
+    from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
 
 VIENNA = ZoneInfo("Europe/Vienna")
 DAY = date(2026, 12, 4)
@@ -89,6 +90,50 @@ def report_of(
     return WifiReport(**{**fields, **changed})
 
 
+@dataclass
+class StoredSamples:
+    """The stored samples as the report reads them, from memory.
+
+    Attributes:
+        speakers: Each speaker's readings, oldest first.
+        refuses: What every open raises; ``None`` opens.
+        on_open: Called at each open, for a test that looks at that moment.
+        opened: How often it was opened.
+        is_open: Whether a reader is open now.
+        read: The bounds of each read, in order.
+    """
+
+    speakers: Mapping[str, Sequence[Reading]] = field(default_factory=dict[str, "Sequence[Reading]"])
+    refuses: Exception | None = None
+    on_open: Callable[[], None] | None = None
+    opened: int = 0
+    is_open: bool = False
+    read: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])
+
+    @contextmanager
+    def __call__(self) -> Generator[StoredSamples]:
+        """Open them for one report."""
+        self.opened += 1
+        if self.on_open is not None:
+            self.on_open()
+        if self.refuses is not None:
+            raise self.refuses
+        self.is_open = True
+        try:
+            yield self
+        finally:
+            self.is_open = False
+
+    def device_ids(self) -> tuple[str, ...]:
+        """The speakers that have samples."""
+        return tuple(self.speakers)
+
+    def readings(self, device_id: str, *, since: int, until: int) -> Iterator[Reading]:
+        """One speaker's readings in the bounds."""
+        self.read.append((since, until))
+        return (seen for seen in self.speakers[device_id] if since <= seen.ts < until)
+
+
 def _die(sides: int, *throw: int) -> int:
     """A number below ``sides`` that looks random and is the same in every run."""
     return int.from_bytes(sha256(repr(throw).encode()).digest()[:4]) % sides
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_serve_wifi_report.py tests/test_wifi_report_build.py`

Expected (measured with the tests alone on the task before):

```text
ERROR tests/test_serve_wifi_report.py
ERROR tests/test_wifi_report_build.py
2 errors
```

- [ ] **Step 3: Write the code**

Patch `src/soundtouch_watchdog/domain/errors.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/errors.py b/src/soundtouch_watchdog/domain/errors.py
index 605cf13..260b9e5 100644
--- a/src/soundtouch_watchdog/domain/errors.py
+++ b/src/soundtouch_watchdog/domain/errors.py
@@ -618,6 +618,23 @@ class WifiStoreError(Exception):
         self.detail = detail
 
 
+class WifiReportTooSlowError(Exception):
+    """The samples of one Wi-Fi report could not be read in the time a pass may spend on it.
+
+    Attributes:
+        budget_s: The time it was given, in seconds.
+
+    Example:
+        >>> str(WifiReportTooSlowError(25.0))
+        'reading its samples took longer than 25 s; a smaller report_days reads fewer'
+    """
+
+    def __init__(self, budget_s: float) -> None:
+        """Name the budget in the message."""
+        super().__init__(f"reading its samples took longer than {budget_s:g} s; a smaller report_days reads fewer")
+        self.budget_s = budget_s
+
+
 __all__ = [
     "ConfigurationError",
     "DatabaseMissingError",
@@ -640,5 +657,6 @@ __all__ = [
     "StateLockWaitStoppedError",
     "StateUnreadableReason",
     "StoreFault",
+    "WifiReportTooSlowError",
     "WifiStoreError",
 ]
```

Patch `src/soundtouch_watchdog/application/ports.py`:

```diff
diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index ba8c12d..3f880c7 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -15,7 +15,7 @@ from __future__ import annotations
 from typing import TYPE_CHECKING, Any, Protocol
 
 if TYPE_CHECKING:
-    from collections.abc import Callable, Iterator, Mapping, Sequence
+    from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
     from contextlib import AbstractContextManager
     from pathlib import Path
 
@@ -43,6 +43,7 @@ if TYPE_CHECKING:
     from .serve import ServeLoop
     from .site import SiteAccess
     from .state import StoredState
+    from .wifi_report import WifiReporter
 
 
 class GetConfig(Protocol):
@@ -476,6 +477,30 @@ class OpenSamples(Protocol):
     def __call__(self) -> AbstractContextManager[SampleReader]: ...
 
 
+class MakeWifiReporter(Protocol):
+    """Make what builds the daily Wi-Fi report, reading the database at ``db_path``."""
+
+    def __call__(self, settings: WatchdogSettings, /, *, db_path: Path) -> WifiReporter: ...
+
+
+class AccessPointNames(Protocol):
+    """Find names for radio addresses on this host's own network."""
+
+    @property
+    def budget_s(self) -> float:
+        """The longest one lookup can take, in seconds."""
+        ...
+
+    def look_up(self, radios: Collection[str], *, near: Collection[str]) -> Mapping[str, str]:
+        """A name per radio address, for those that have one; never an error.
+
+        Args:
+            radios: The radio addresses, in lower case.
+            near: Addresses of the speakers, which say which network to ask.
+        """
+        ...
+
+
 class ProbeStateAccess(Protocol):
     """Prove whether this user may write the state at ``path``, without writing the state.
 
```

Patch `src/soundtouch_watchdog/application/serve.py`:

```diff
diff --git a/src/soundtouch_watchdog/application/serve.py b/src/soundtouch_watchdog/application/serve.py
index 17d1eec..c41dfc6 100644
--- a/src/soundtouch_watchdog/application/serve.py
+++ b/src/soundtouch_watchdog/application/serve.py
@@ -20,7 +20,9 @@ Before a message is sent, the pass deadline is extended by the sum of the notifi
 (:attr:`~.ports.Notifier.budget_s`; the settings check the pass still ends inside its interval).
 Each notifier is held to its own budget, so a slow or hanging one spends its own share and never
 the read's or another notifier's: the deadline cannot end the process before every notifier was
-tried. A pass is extended for delivery once: a pass that sent its message and then failed (its
+tried. While the Wi-Fi speakers are sampled the extension also holds the time the daily report
+may take (:attr:`~.wifi_report.WifiReporter.budget_s`), which is built after the pass released the
+state lock. A pass is extended for delivery once: a pass that sent its message and then failed (its
 record could not be saved) sends its failing-pass report inside what that extension and its
 deadline have left, so no pass works longer than the figure below. What is left is at least the
 pass deadline less the longest its read can take under the timeouts' budgets, so that report can
@@ -177,10 +179,19 @@ from ..domain.errors import StartMessageUndeliveredError, StateLockBusyError, St
 from ..domain.message_part import MessagePart
 from ..domain.policy import record_delivery
 from ..domain.repair_types import repair_modes_text
-from ..domain.routing import DueParts, Routed, Settled, route_start, settle, with_routed_notes
+from ..domain.routing import (
+    DueParts,
+    Routed,
+    Settled,
+    route_start,
+    settle,
+    with_routed_notes,
+    with_routed_wifi_report,
+)
 from ..domain.self_report import CorruptReport, SelfNotes, Start, compose_failing
 from ..domain.text import describe_exception, scrubbed_traceback, without_url_secrets
 from ..domain.wedge_report import mark_wedge_reported
+from ..domain.wifi_report_due import ReportDue
 from .account_repair import AccountRepairPorts
 from .clock_repair import ClockRepairPorts
 from .confirm_clock import ConfirmClock
@@ -191,6 +202,7 @@ from .site import speaker_waves
 from .state import CorruptNotice, CorruptNotices, FailingPasses
 from .watch_pass import PassKind, PassPorts, fallback_devices, log_pass, run_pass
 from .wedge_repair import WedgePorts
+from .wifi_report import WifiOwed
 from .wifi_set import WifiSetRecorder
 
 if TYPE_CHECKING:
@@ -221,6 +233,7 @@ if TYPE_CHECKING:
     from .site import SiteAccess
     from .state import StoredState
     from .watch_pass import PassConfig, PassOutcome
+    from .wifi_report import WifiReporter, WifiSettled
 
 __all__ = [
     "DELIVERY_NOT_RECORDED",
@@ -345,6 +358,8 @@ class ServePorts:
             (:mod:`.wifi_set`); ``None`` while Wi-Fi sampling is off, and then nothing is recorded.
         sampler: The Wi-Fi sampler the loop runs on its own thread (see the module); ``None`` while
             Wi-Fi sampling is off, and then nothing samples.
+        wifi_report: Builds the daily Wi-Fi report between a pass and its delivery; ``None`` while
+            Wi-Fi sampling is off, and then none is owed and the state keeps no day of one.
     """
 
     open_site: Callable[[], AbstractContextManager[SiteAccess]]
@@ -361,6 +376,7 @@ class ServePorts:
     check_wifi_db: Callable[[int], Path | None] | None = None
     wifi_set: WifiSetStore | None = None
     sampler: Sampler | None = None
+    wifi_report: WifiReporter | None = None
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -410,6 +426,7 @@ class SendRecord:
         configured: The name of every configured notifier.
         floors: Each notifier's floors as the loop knows them after this send; ``None`` keeps the
             loaded ones.
+        wifi: The day of the Wi-Fi report now settled; ``None`` leaves the loaded one.
     """
 
     delivery: Delivery | None
@@ -417,13 +434,14 @@ class SendRecord:
     notices: CorruptNotices
     configured: Collection[str]
     floors: Floors | None = None
+    wifi: WifiSettled | None = None
 
 
 def _taken(delivery: Delivery | None) -> frozenset[str]:
     return frozenset() if delivery is None else frozenset(n for n, o in delivery.outcomes.items() if o.ok)
 
 
-def _due(outcome: PassOutcome, carried: Carried) -> DueParts:
+def _due(outcome: PassOutcome, carried: Carried, wifi: WifiOwed) -> DueParts:
     return DueParts(
         recoveries=frozenset(outcome.folded.recoveries),
         first_pass=outcome.first_pass_summary_since is not None,
@@ -432,6 +450,7 @@ def _due(outcome: PassOutcome, carried: Carried) -> DueParts:
         clock_repairs=frozenset(report.key for report in outcome.clock_reports),
         account_repairs=frozenset(report.key for report in outcome.account_reports),
         wedge_repairs=frozenset(report.key for report in outcome.wedge_reports),
+        wifi_report=wifi.report is not None,
     )
 
 
@@ -491,7 +510,8 @@ def recorded_state(
     corrupt notice (the state file's, the database's) by compare and clear, a repair report by
     compare and mark (only the stored record of the repair it carried:
     :func:`~..domain.clock_report.mark_reported`,
-    :func:`~..domain.account_report.mark_account_reported`). The failing
+    :func:`~..domain.account_report.mark_account_reported`), the Wi-Fi report's day the same way
+    (:meth:`~.state.StoredState.wifi_reported`). The failing
     passes are the loop's own, written whole: the loop is their only writer, and it decides them;
     so are the message floors.
 
@@ -527,6 +547,8 @@ def recorded_state(
     if settled.wedge_repairs:
         marked = mark_wedge_reported(state.account_repairs, settled.wedge_repairs)
         state = dataclasses.replace(state, account_repairs=marked)
+    if sent.wifi is not None:
+        state = state.wifi_reported(sent.wifi.day, after=sent.wifi.after)
     return state
 
 
@@ -672,6 +694,9 @@ class ServeLoop:
         # Health is watched only where something is sent: a silent notifier's streak never ends.
         self._configured = config.passes.routing.heard_from()
         self._delivery_s = sum(notifier.budget_s for notifier in ports.notifiers)
+        if ports.wifi_report is not None:
+            # Built once the pass is over, so it is paid for out of the same extension.
+            self._delivery_s += ports.wifi_report.budget_s
         self._schedule = _Schedule(site_pass_s=config.site_pass_s, station_pass_s=config.station_pass_s)
         self._failing = FailingPasses()
         # Each notifier's two hourly floors: loaded at start, then decided here and written whole
@@ -1044,7 +1069,8 @@ class ServeLoop:
     def _deliver(self, outcome: PassOutcome, guard: PassGuard) -> None:
         self._join(outcome.state.failing_passes)
         carried = self._owed(outcome)
-        routed = self._with_notes(outcome.routed, carried)
+        wifi = self._wifi_owed(outcome, guard)
+        routed = self._with_wifi_report(self._with_notes(outcome.routed, carried), wifi)
         self._log_uncarried_corrupt(carried, where="pass")
         self._log_uncarried_repairs(outcome)
         gated = self._gate(routed, kind=FloorKind.MESSAGE)
@@ -1054,7 +1080,7 @@ class ServeLoop:
             # Every notifier may take its whole budget: the deadline grows by their sum first.
             self._for_delivery(guard)
             delivery = deliver_each(messages, self._ports.notifiers)
-        settled = settle(gated.routed, taken=_taken(delivery), due=_due(outcome, carried), held=gated.held)
+        settled = settle(gated.routed, taken=_taken(delivery), due=_due(outcome, carried, wifi), held=gated.held)
         self._sent(gated, delivery, where="pass", named=False)
         if carried.recovery and settled.recovered:
             # The owner was told passes complete again (or no notifier is to say it): every streak
@@ -1067,9 +1093,36 @@ class ServeLoop:
             notices=carried.notices,
             configured=self._configured,
             floors=self._floors,
+            wifi=self._wifi_settled(wifi, delivered=settled.wifi_report),
         )
         self._record_and_beat(outcome, sent, guard=guard, held=bool(gated.held))
 
+    def _wifi_owed(self, outcome: PassOutcome, guard: PassGuard) -> WifiOwed:
+        # Owed only while sampling is on and somebody would be sent it: with neither, the state
+        # keeps no day, and a site switched on later starts with the next report.
+        reporter = self._ports.wifi_report
+        if reporter is None or not self._config.passes.routing.carriers(MessagePart.WIFI_REPORT):
+            return WifiOwed(due=ReportDue())
+        after = outcome.state.wifi_reported_day
+        due = reporter.due(after, now=self._ports.clock.now())
+        if due.day is None:
+            return WifiOwed(due=due, after=after)
+        self._for_delivery(guard)
+        return WifiOwed(due=due, report=reporter.report(due.day), after=after)
+
+    def _with_wifi_report(self, routed: Mapping[str, Routed], wifi: WifiOwed) -> Mapping[str, Routed]:
+        switches = self._config.passes.routing.by_notifier
+        return {
+            name: with_routed_wifi_report(r, switches=switches[name], report=wifi.report) for name, r in routed.items()
+        }
+
+    def _wifi_settled(self, wifi: WifiOwed, *, delivered: bool) -> WifiSettled | None:
+        reporter, day = self._ports.wifi_report, wifi.due.day
+        if delivered and reporter is not None and day is not None:
+            reporter.delivered(day)
+            logger.info("pass: the Wi-Fi report for %s was delivered", day, extra={"wifi_report_day": day.isoformat()})
+        return wifi.settled(delivered=delivered)
+
     def _gate(self, routed: Mapping[str, Routed], *, kind: FloorKind) -> Gated:
         # The hourly floor of kind, decided on the clock as the messages would go out.
         passes = self._config.passes
@@ -1117,7 +1170,7 @@ class ServeLoop:
         # A delivery teaches the notifier health; a settled part is a mark to write; a stale
         # failing count is the loop's own to save.
         stale = outcome.state.failing_passes != self._failing.ended()
-        return sent.delivery is not None or sent.settled.anything or stale
+        return sent.delivery is not None or sent.settled.anything or stale or sent.wifi is not None
 
     def _join(self, stored: FailingPasses) -> None:
         # After a start that could not read the state, a completed pass is the first read of it:
```

Create `src/soundtouch_watchdog/application/wifi_report.py`:

```python
"""Build the daily Wi-Fi report from the stored samples, and remember which day ``serve`` owes.

One speaker is folded at a time while its samples stream past, so memory holds the report and
never the samples. The database is closed before any access point is looked up: a read left open
would keep the sampler's log from being folded back into the file.

``serve`` builds the report between a pass and its delivery, outside the state lock. The read is
given :data:`READ_BUDGET_S`; a report that is not read by then, or cannot be read, is not sent, the
log says why, and the next pass tries again. A database that is missing is no error here: the
report then says that no sample was stored, which is what the owner has to hear.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    WifiReportTooSlowError,
    WifiStoreError,
)
from ..domain.text import exception_text
from ..domain.wifi_fold import FoldRules, fold_speaker, ranked
from ..domain.wifi_report import WifiReport, day_windows
from ..domain.wifi_report_due import ReportDue

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
    from datetime import date

    from ..domain.wifi_report import DayWindow, Reading, SignalLimits, SpeakerReport
    from ..domain.wifi_report_due import ReportTime
    from .ports import AccessPointNames, OpenSamples, SampleReader

__all__ = [
    "READ_BUDGET_S",
    "WifiOwed",
    "WifiReportConfig",
    "WifiReportPorts",
    "WifiReporter",
    "WifiSettled",
    "build_report",
]

logger = logging.getLogger(__name__)

#: How long ``serve`` may read samples for one report.
READ_BUDGET_S = 25.0


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiReportConfig:
    """What the report covers and how it is read.

    Attributes:
        site: The site's name.
        due: The time of day it is due, and the zone its days are cut in.
        days: How many days it covers.
        interval_s: Seconds between two samples.
        limits: The signal levels' limits.
        access_points: The names set by hand, by radio address; they win over a looked-up name.
    """

    site: str
    due: ReportTime
    days: int
    interval_s: int
    limits: SignalLimits
    access_points: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiReportPorts:
    """What the report is read through.

    Attributes:
        open_samples: Opens the stored samples for reading.
        names: Looks access points up; ``None`` when the settings switch that off.
        monotonic: The clock the read's budget is measured on.
    """

    open_samples: OpenSamples
    names: AccessPointNames | None
    monotonic: Callable[[], float] = time.monotonic


def build_report(
    config: WifiReportConfig,
    ports: WifiReportPorts,
    *,
    windows: Sequence[DayWindow],
    budget_s: float | None = None,
) -> WifiReport:
    """The report over ``windows``.

    Args:
        config: What the report covers.
        ports: What it is read through.
        windows: The days, oldest first; at least one.
        budget_s: How long the read may take; ``None`` for as long as it takes.

    Returns:
        The report. A speaker without a sample in the windows is left out.

    Raises:
        DatabaseMissingError: No sample was ever stored.
        DatabaseNewerError: A newer release wrote the database.
        DatabaseOlderError: ``serve`` has not migrated the database yet.
        SqliteTooOldError: The linked SQLite is older than the store's floor.
        WifiReportTooSlowError: The read took longer than ``budget_s``.
        WifiStoreError: The database refused the open or a read.
    """
    limit = _ReadLimit(budget_s, ports.monotonic)
    with ports.open_samples() as reader:
        speakers = _speakers(
            reader, FoldRules(windows=tuple(windows), interval_s=config.interval_s, tz=config.due.tz), limit
        )
    return WifiReport(
        site=config.site,
        interval_s=config.interval_s,
        limits=config.limits,
        windows=tuple(windows),
        speakers=speakers,
        access_points=_names(config, ports.names, speakers),
    )


class _ReadLimit:
    # Bounds a read by looking at the clock between two samples: SQLite steps a row at a time.
    def __init__(self, budget_s: float | None, monotonic: Callable[[], float]) -> None:
        self._budget_s = budget_s
        self._monotonic = monotonic
        self._started = monotonic()

    def over(self, readings: Iterable[Reading]) -> Iterator[Reading]:
        for reading in readings:
            if self._budget_s is not None and self._monotonic() - self._started > self._budget_s:
                raise WifiReportTooSlowError(self._budget_s)
            yield reading


def _speakers(reader: SampleReader, rules: FoldRules, limit: _ReadLimit) -> tuple[SpeakerReport, ...]:
    # One interval early: the sample before the first day says which radio it started on.
    since, until = rules.windows[0].start - rules.interval_s, rules.windows[-1].end
    folded = (
        fold_speaker(device_id, limit.over(reader.readings(device_id, since=since, until=until)), rules=rules)
        for device_id in reader.device_ids()
    )
    return ranked([speaker for speaker in folded if speaker is not None])


def _names(
    config: WifiReportConfig, names: AccessPointNames | None, speakers: Sequence[SpeakerReport]
) -> Mapping[str, str]:
    by_hand = config.access_points
    unnamed = sorted({radio for speaker in speakers for radio in _radios(speaker)} - by_hand.keys())
    if names is None or not unnamed:
        return by_hand
    near = sorted({speaker.address for speaker in speakers if speaker.address})
    return {**names.look_up(unnamed, near=near), **by_hand}


def _radios(speaker: SpeakerReport) -> Iterator[str]:
    for link in speaker.links:
        yield link.bssid
    for day in speaker.days:
        yield from (share.link.bssid for share in day.links)
        for change in day.changes:
            yield from (change.before.bssid, change.after.bssid)


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiSettled:
    """What a pass writes about the report.

    Attributes:
        day: The day now settled.
        after: The day the state held when the pass decided, so a state changed since is left alone.
    """

    day: date
    after: date | None


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiOwed:
    """What one pass owes of the daily report.

    Attributes:
        due: The day to report, or the day to settle without a report.
        report: The report of that day; ``None`` when none is owed or it could not be built.
        after: The day the state held.
    """

    due: ReportDue
    report: WifiReport | None = None
    after: date | None = None

    def settled(self, *, delivered: bool) -> WifiSettled | None:
        """What to record: the day delivered, or the day settled without a report; ``None`` for nothing."""
        day = self.due.day if delivered and self.report is not None else self.due.settle
        return None if day is None else WifiSettled(day=day, after=self.after)


class WifiReporter:
    """The daily report as ``serve``'s loop asks for it, on the loop's own thread.

    The built report is kept until its day is settled, so an hour behind the message floor does
    not read the samples again on every pass.
    """

    def __init__(self, config: WifiReportConfig, ports: WifiReportPorts) -> None:
        """Keep the settings and the ports; nothing is read until a report is owed."""
        self._config = config
        self._ports = ports
        self._built: WifiReport | None = None
        self._told: date | None = None
        self._warned: tuple[date, str] | None = None

    @property
    def budget_s(self) -> float:
        """The longest one report can take: its read and the look-up of its access points."""
        return READ_BUDGET_S + (0.0 if self._ports.names is None else self._ports.names.budget_s)

    def due(self, settled: date | None, *, now: int) -> ReportDue:
        """What is owed at ``now``.

        Args:
            settled: The last day settled, as the state holds it.
            now: Epoch seconds.

        Returns:
            The day to report, or the day to record. A day that was delivered while its record
            could not be written is recorded now and not sent again.
        """
        due = self._config.due.due(settled, now=now)
        return ReportDue(settle=due.day) if due.day is not None and due.day == self._told else due

    def report(self, day: date) -> WifiReport | None:
        """The report of ``day``, built once and kept; ``None`` when it cannot be built now.

        Args:
            day: The last day it covers.

        Returns:
            The report. Why there is none is logged, once per day and reason.
        """
        if self._built is None or self._built.day != day:
            self._built = self._build(day)
        return self._built

    def delivered(self, day: date) -> None:
        """Remember that ``day``'s report reached a notifier, and drop it."""
        self._told = day
        self._built = None

    def _build(self, day: date) -> WifiReport | None:
        windows = day_windows(day, days=self._config.days, tz=self._config.due.tz)
        try:
            return build_report(self._config, self._ports, windows=windows, budget_s=READ_BUDGET_S)
        except DatabaseMissingError:
            return WifiReport(
                site=self._config.site, interval_s=self._config.interval_s, limits=self._config.limits, windows=windows
            )
        except (
            DatabaseNewerError,
            DatabaseOlderError,
            SqliteTooOldError,
            WifiReportTooSlowError,
            WifiStoreError,
        ) as exc:
            self._warn(day, exception_text(exc))
            return None

    def _warn(self, day: date, reason: str) -> None:
        if self._warned == (day, reason):
            return
        self._warned = (day, reason)
        logger.warning("the Wi-Fi report for %s could not be built and stays owed: %s", day, reason)
```

Patch `src/soundtouch_watchdog/adapters/config/watchdog.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/config/watchdog.py b/src/soundtouch_watchdog/adapters/config/watchdog.py
index ab5ed58..e5800dc 100644
--- a/src/soundtouch_watchdog/adapters/config/watchdog.py
+++ b/src/soundtouch_watchdog/adapters/config/watchdog.py
@@ -13,6 +13,7 @@ import re
 import socket
 import threading
 from dataclasses import dataclass
+from datetime import time
 from ipaddress import IPv4Address, IPv6Address, ip_address
 from itertools import pairwise
 from pathlib import Path
@@ -36,6 +37,7 @@ from pydantic import (
 from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError
 
 from soundtouch_watchdog import __init__conf__
+from soundtouch_watchdog.adapters.access_points import LOOKUP_BUDGET_S
 from soundtouch_watchdog.adapters.speaker.ssh import known_hosts_problem
 from soundtouch_watchdog.adapters.speaker.ssh_clock import GATEWAY_TIMEOUT_S
 from soundtouch_watchdog.application.account_repair import PRESET_BUTTONS, STORE_GAP_S, RepairWrites, repair_reserve_s
@@ -49,6 +51,7 @@ from soundtouch_watchdog.application.site import (
 )
 from soundtouch_watchdog.application.watch_pass import AccountRepairConfig, PassConfig
 from soundtouch_watchdog.application.wedge_repair import press_reserve_s
+from soundtouch_watchdog.application.wifi_report import READ_BUDGET_S, WifiReportConfig
 from soundtouch_watchdog.domain.account_repair import AccountRepairPolicy, latch_words
 from soundtouch_watchdog.domain.baseline import ACCOUNT_ENDING_CHARS
 from soundtouch_watchdog.domain.clock_repair import ClockRepairPolicy
@@ -61,6 +64,8 @@ from soundtouch_watchdog.domain.routing import MessageRouting, NotifierSwitches
 from soundtouch_watchdog.domain.text import exception_text, is_control_character, strip_control_characters
 from soundtouch_watchdog.domain.wedge_repair import WedgePolicy
 from soundtouch_watchdog.domain.wifi import HOUR_S
+from soundtouch_watchdog.domain.wifi_report import SignalLimits
+from soundtouch_watchdog.domain.wifi_report_due import ReportTime
 
 from .text_fields import text_only
 
@@ -118,8 +123,11 @@ __all__ = [
     "state_file",
     "state_lock_wait_s",
     "wedge_repair_policy",
+    "wifi_report_config",
 ]
 
+#: How long serve may take to build the Wi-Fi report, on top of the notifiers' budgets.
+_WIFI_REPORT_BUDGET_S = READ_BUDGET_S + LOOKUP_BUDGET_S
 _STATE_FILE_NAME = "state.json"
 _SITE_NAME_LIMIT = 64
 _HTTP_URL: TypeAdapter[AnyHttpUrl] = TypeAdapter(AnyHttpUrl)
@@ -1329,7 +1337,8 @@ def _after_the_deadline_s(settings: WatchdogSettings) -> float:
     # serve extends a pass's deadline by the notifiers' budgets before it delivers, and by the
     # heartbeat's timeout before it pings, so a pass may work that much longer; it must still end
     # inside its interval. Email is counted whether or not it is configured (its own section
-    # says); the heartbeat only when a URL is set, since nothing pings without one.
+    # says); the heartbeat only when a URL is set, since nothing pings without one. The Wi-Fi
+    # report is built in the same extension.
     pinged_s = settings.heartbeat.timeout_s if settings.heartbeat.enabled else 0.0
     return delivery_budget_s(settings) + pinged_s
 
@@ -1350,6 +1359,8 @@ def _delivery_problem(settings: WatchdogSettings) -> str:
         if settings.heartbeat.enabled
         else ("the notifiers'", "ntfy.timeout_s and timeouts.email_budget_s")
     )
+    if settings.wifi.enabled:
+        keys = f"{keys}, and {_WIFI_REPORT_BUDGET_S:g} s to build the Wi-Fi report while wifi.enabled is on"
     return (
         f"intervals.pass_deadline_s ({intervals.pass_deadline_s}) plus {whose} budgets "
         f"({_after_the_deadline_s(settings):g} s: {keys}) must be shorter than intervals.site_pass_s "
@@ -1799,17 +1810,40 @@ def one_slow_pass_s(timeouts: Timeouts) -> float:
 
 
 def delivery_budget_s(settings: WatchdogSettings) -> float:
-    """The longest one delivery can take: the budget of every notifier these settings can make.
+    """The longest one delivery can take: every notifier these settings can make, and the Wi-Fi report's build.
 
     Both are counted whether or not they are configured (email is configured in its own
     section): a check against this sum holds for any combination of them. Each notifier states
-    the same budget as its ``budget_s``.
+    the same budget as its ``budget_s``. The report counts while sampling is on, and with its
+    look-up of access points whether or not that is switched on.
 
     Examples:
         >>> delivery_budget_s(WatchdogSettings())
         70.0
+        >>> delivery_budget_s(WatchdogSettings(wifi=WifiSettings(enabled=True)))
+        100.0
     """
-    return settings.ntfy.timeout_s + settings.timeouts.email_budget_s
+    report_s = _WIFI_REPORT_BUDGET_S if settings.wifi.enabled else 0.0
+    return settings.ntfy.timeout_s + settings.timeouts.email_budget_s + report_s
+
+
+def wifi_report_config(settings: WatchdogSettings) -> WifiReportConfig:
+    """What the daily Wi-Fi report covers, from these settings.
+
+    Examples:
+        >>> config = wifi_report_config(WatchdogSettings())
+        >>> config.due.at.isoformat(), config.days, config.interval_s
+        ('07:00:00', 7, 60)
+    """
+    wifi = settings.wifi
+    return WifiReportConfig(
+        site=settings.alerts.site_name(),
+        due=ReportTime(time.fromisoformat(wifi.report_at), settings.alerts.zone()),
+        days=wifi.report_days,
+        interval_s=wifi.sample_interval_s,
+        limits=SignalLimits(good=wifi.good_dbm, fair=wifi.fair_dbm, weak=wifi.weak_dbm),
+        access_points=wifi.access_points,
+    )
 
 
 def load_watchdog_settings(config_dict: Mapping[str, Any], *, resolve: Resolve | None = None) -> WatchdogSettings:
```

Create `src/soundtouch_watchdog/adapters/memory/access_points.py`:

```python
"""The look-up of access points' names for tests: from a mapping, never from a network."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

__all__ = ["LookUp", "NamedAccessPoints"]


@dataclass(frozen=True, slots=True)
class LookUp:
    """One look-up: the radio addresses it asked for and the speakers' addresses it named."""

    radios: tuple[str, ...]
    near: tuple[str, ...]


@dataclass(slots=True)
class NamedAccessPoints:
    """Names access points from ``names`` and records what each look-up asked for.

    Attributes:
        names: The names it knows, by radio address.
        budget_s: What it says a look-up may take.
        asked: Each look-up, in order.
    """

    names: dict[str, str] = field(default_factory=dict[str, str])
    budget_s: float = 5.0
    asked: list[LookUp] = field(default_factory=list[LookUp])

    def look_up(self, radios: Collection[str], *, near: Collection[str]) -> Mapping[str, str]:
        """The names known for ``radios``."""
        self.asked.append(LookUp(radios=tuple(radios), near=tuple(near)))
        return {radio: self.names[radio] for radio in radios if radio in self.names}
```

Patch `src/soundtouch_watchdog/adapters/memory/serve.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/memory/serve.py b/src/soundtouch_watchdog/adapters/memory/serve.py
index e3bd2f0..2139c3b 100644
--- a/src/soundtouch_watchdog/adapters/memory/serve.py
+++ b/src/soundtouch_watchdog/adapters/memory/serve.py
@@ -19,6 +19,7 @@ from typing import TYPE_CHECKING
 from soundtouch_watchdog.domain.notify import SendOutcome
 
 from ..notifiers import email_configured
+from .access_points import NamedAccessPoints
 from .clock import RecordingClockSetter
 
 if TYPE_CHECKING:
@@ -111,11 +112,13 @@ class ServeDoubles:
             records the state directory each maker built it for.
         sampler_shells: Each speaker shell the Wi-Fi sampler's maker was handed (only while
             sampling is on), so a test sees which shell its probes' ssh runs through.
+        access_points: Names the access points of the daily Wi-Fi report.
     """
 
     heartbeat: SpyHeartbeat = field(default_factory=SpyHeartbeat)
     clock_setter: RecordingClockSetter = field(default_factory=RecordingClockSetter)
     sampler_shells: list[SpeakerShell] = field(default_factory=list["SpeakerShell"])
+    access_points: NamedAccessPoints = field(default_factory=NamedAccessPoints)
 
 
 class RecordedTimer:
```

Patch `src/soundtouch_watchdog/composition/__init__.py`:

```diff
diff --git a/src/soundtouch_watchdog/composition/__init__.py b/src/soundtouch_watchdog/composition/__init__.py
index 3468cf7..3f9d146 100644
--- a/src/soundtouch_watchdog/composition/__init__.py
+++ b/src/soundtouch_watchdog/composition/__init__.py
@@ -7,6 +7,9 @@ import time
 from dataclasses import dataclass
 from typing import TYPE_CHECKING
 
+# The names of access points, from this host's own network
+from ..adapters.access_points import NetworkNames
+
 # The account repair's writer and the limits of one service call
 from ..adapters.aftertouch.client import ServiceCallLimits
 from ..adapters.aftertouch.repair_writer import HttpRepairWriter
@@ -24,6 +27,7 @@ from ..adapters.config.watchdog import (
     pass_config,
     serve_config,
     state_lock_wait_s,
+    wifi_report_config,
 )
 
 # Email services
@@ -57,6 +61,7 @@ from ..application.repair_command import RepairCommandConfig, run_repair_command
 from ..application.repair_reset import ResetConfig, run_repair_reset
 from ..application.sampler import Sampler, SamplerConfig, SamplerPorts
 from ..application.serve import ServeLoop, ServePorts, ServeSeams
+from ..application.wifi_report import WifiReporter, WifiReportPorts
 
 # Static conformance assertions - pyright verifies that each adapter function
 # structurally satisfies its corresponding Protocol at type-check time.
@@ -75,6 +80,7 @@ if TYPE_CHECKING:
     from ..adapters.memory.site import FakeSite
     from ..application.accept import AcceptOutcome, AcceptRequest
     from ..application.ports import (
+        AccessPointNames,
         BuildServeLoop,
         CheckLoggingConfig,
         Clock,
@@ -95,6 +101,7 @@ if TYPE_CHECKING:
         MakePresetStorer,
         MakeRepairWriter,
         MakeSampler,
+        MakeWifiReporter,
         Notifier,
         Now,
         OpenSite,
@@ -134,6 +141,7 @@ if TYPE_CHECKING:
     _assert_production_install_ports: MakeInstallPorts = production_install_ports
     _assert_which: Which = shutil.which
     _assert_who_runs: WhoRuns = this_user
+    _assert_network_names: AccessPointNames = NetworkNames()
 
 
 @dataclass(frozen=True, slots=True)
@@ -403,16 +411,36 @@ def sampler_for(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell, d
     )
 
 
+def wifi_reporter_for(
+    settings: WatchdogSettings, /, *, db_path: Path, names: AccessPointNames | None = None
+) -> WifiReporter:
+    """What builds the daily Wi-Fi report ``serve`` sends while ``[watchdog.wifi] enabled`` is on.
+
+    Args:
+        settings: The watchdog settings: ``[watchdog.wifi]``, ``alerts.timezone`` and ``alerts.site``.
+        db_path: The database file, opened for reading only.
+        names: Looks access points up; this host's own network when ``None``. Not asked while
+            ``access_point_dns`` is off.
+
+    Returns:
+        The reporter; nothing was read yet.
+    """
+    looked_up = (names or NetworkNames()) if settings.wifi.access_point_dns else None
+    ports = WifiReportPorts(open_samples=lambda: WatchdogDb.open(db_path, read_only=True), names=looked_up)
+    return WifiReporter(wifi_report_config(settings), ports)
+
+
 @dataclass(frozen=True, slots=True, kw_only=True)
 class _WifiPorts:
-    # serve's three Wi-Fi ports, all None while sampling is off.
+    # serve's Wi-Fi ports, all None while sampling is off.
     check_wifi_db: Callable[[int], Path | None] | None = None
     wifi_set: WifiSetStore | None = None
     sampler: Sampler | None = None
+    wifi_report: WifiReporter | None = None
 
 
 def _wifi_ports(
-    settings: WatchdogSettings, *, state_dir: Path, speaker_shell: SpeakerShell, clock: Clock, make: MakeSampler
+    settings: WatchdogSettings, *, state_dir: Path, speaker_shell: SpeakerShell, clock: Clock, makers: ServeMakers
 ) -> _WifiPorts:
     # While sampling is off nothing may open, check or create the database: a site that does not
     # sample keeps its state directory as it was.
@@ -422,7 +450,8 @@ def _wifi_ports(
     return _WifiPorts(
         check_wifi_db=lambda now: set_aside_if_damaged(path, now=now),
         wifi_set=PerCallWifiSet(path),
-        sampler=make(settings, speaker_shell=speaker_shell, db_path=path, clock=clock),
+        sampler=makers.sampler(settings, speaker_shell=speaker_shell, db_path=path, clock=clock),
+        wifi_report=makers.wifi_report(settings, db_path=path),
     )
 
 
@@ -437,6 +466,7 @@ class ServeMakers:
         key_presser: Makes the POWER presser, or ``None`` while the wedge repair is not live.
         preset_storer: Makes the preset storer, or ``None`` while the short repair is not live.
         sampler: Makes the Wi-Fi sampler; asked only while ``[watchdog.wifi] enabled`` is on.
+        wifi_report: Makes what builds the daily Wi-Fi report, asked under the same condition.
     """
 
     heartbeat: MakeHeartbeat = HttpHeartbeat
@@ -445,6 +475,7 @@ class ServeMakers:
     key_presser: MakeKeyPresser = key_presser_for
     preset_storer: MakePresetStorer = preset_storer_for
     sampler: MakeSampler = sampler_for
+    wifi_report: MakeWifiReporter = wifi_reporter_for
 
 
 def serve_loop_builder(
@@ -468,15 +499,15 @@ def serve_loop_builder(
 
     While ``[watchdog.wifi] enabled`` is on, the loop gets the Wi-Fi sample database
     (``watchdog.sqlite`` beside the state file): the start's check that moves a damaged one aside,
-    the per-pass store of the Wi-Fi set, and the sampler. While it is off it gets none of them, and
-    nothing opens, checks or creates that file.
+    the per-pass store of the Wi-Fi set, the sampler and the daily report. While it is off it gets
+    none of them, and nothing opens, checks or creates that file.
     """
     made = makers if makers is not None else ServeMakers()
 
     def build_serve_loop(settings: WatchdogSettings, *, notifiers: Sequence[Notifier]) -> ServeLoop:
         store = open_state_store(settings, create=True)
         shell = SpeakerShell(settings.ssh, state_dir=store.path.parent)
-        wifi = _wifi_ports(settings, state_dir=store.path.parent, speaker_shell=shell, clock=clock, make=made.sampler)
+        wifi = _wifi_ports(settings, state_dir=store.path.parent, speaker_shell=shell, clock=clock, makers=made)
         ports = ServePorts(
             open_site=lambda: open_site(settings),
             store=store,
@@ -492,6 +523,7 @@ def serve_loop_builder(
             check_wifi_db=wifi.check_wifi_db,
             wifi_set=wifi.wifi_set,
             sampler=wifi.sampler,
+            wifi_report=wifi.wifi_report,
         )
         return ServeLoop(
             ports, serve_config(settings, notifiers=[n.name for n in notifiers]), seams=ServeSeams(deadline=deadline)
@@ -676,6 +708,11 @@ def build_testing(
         made.sampler_shells.append(speaker_shell)
         return sampler_for(settings, speaker_shell=speaker_shell, db_path=db_path, clock=clock)
 
+    def make_wifi_reporter(settings: WatchdogSettings, /, *, db_path: Path) -> WifiReporter:
+        # The production reporter over the real file, its names from the doubles: no test sends a
+        # datagram or asks a name service.
+        return wifi_reporter_for(settings, db_path=db_path, names=made.access_points)
+
     def make_clock_setter(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None:
         # The same rule as production, but no test runs ssh through it: the shell is recorded, and
         # the directory its known_hosts is kept in, where the real setter's ssh would use it.
@@ -701,6 +738,7 @@ def build_testing(
             repair_writer=make_repair_writer,
             preset_storer=make_preset_storer,
             sampler=make_sampler,
+            wifi_report=make_wifi_reporter,
         ),
     )
 
@@ -769,5 +807,6 @@ __all__ = [
     "serve_loop_builder",
     "site_opener",
     "state_store_opener",
+    "wifi_reporter_for",
     "writer_for",
 ]
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_serve_wifi_report.py tests/test_wifi_report_build.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `27 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t9.json`:

```json
{
 "tests": [
  "tests/test_wifi_report_build.py",
  "tests/test_serve_wifi_report.py"
 ],
 "arms": [
  {
   "label": "owed with sampling off",
   "file": "src/soundtouch_watchdog/composition/__init__.py",
   "old": "    if not settings.wifi.enabled:\n        return _WifiPorts()\n    path = state_dir",
   "new": "    if not settings.wifi.enabled:\n        return _WifiPorts(wifi_report=makers.wifi_report(settings, db_path=state_dir / DB_FILE_NAME))\n    path = state_dir"
  },
  {
   "label": "owed without a carrier",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "if reporter is None or not self._config.passes.routing.carriers(MessagePart.WIFI_REPORT):",
   "new": "if reporter is None:"
  },
  {
   "label": "built on every pass",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "if self._built is None or self._built.day != day:",
   "new": "if True:"
  },
  {
   "label": "sent again when the record failed",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "return ReportDue(settle=due.day) if due.day is not None and due.day == self._told else due",
   "new": "return due"
  },
  {
   "label": "the read has no limit",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "self._monotonic() - self._started > self._budget_s",
   "new": "False"
  },
  {
   "label": "a looked-up name wins",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "{**names.look_up(unnamed, near=near), **by_hand}",
   "new": "{**by_hand, **names.look_up(unnamed, near=near), **dict.fromkeys(by_hand, \"\")}"
  },
  {
   "label": "looked up although every radio is named",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "if names is None or not unnamed:",
   "new": "if names is None:"
  },
  {
   "label": "looked up with the database open",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "        speakers = _speakers(\n            reader, FoldRules(windows=tuple(windows), interval_s=config.interval_s, tz=config.due.tz), limit\n        )\n",
   "new": "        speakers = _speakers(\n            reader, FoldRules(windows=tuple(windows), interval_s=config.interval_s, tz=config.due.tz), limit\n        )\n        _names(config, ports.names, speakers)\n"
  },
  {
   "label": "no interval before the first day",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "rules.windows[0].start - rules.interval_s, rules",
   "new": "rules.windows[0].start, rules"
  },
  {
   "label": "a warning on every pass",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "if self._warned == (day, reason):",
   "new": "if False:"
  },
  {
   "label": "undelivered counts as settled",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "day = self.due.day if delivered and self.report is not None else self.due.settle",
   "new": "day = self.due.day or self.due.settle"
  },
  {
   "label": "the pass is not extended for the build",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "self._delivery_s += ports.wifi_report.budget_s",
   "new": "self._delivery_s += 0.0"
  },
  {
   "label": "the settings do not count the build",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "report_s = _WIFI_REPORT_BUDGET_S if settings.wifi.enabled else 0.0",
   "new": "report_s = 0.0"
  },
  {
   "label": "the day is not recorded",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "state = state.wifi_reported(sent.wifi.day, after=sent.wifi.after)",
   "new": "pass"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t9.json" --python .venv/bin/python --timeout 120`

Expected: 14 of 14 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(serve): send the daily Wi-Fi report with the pass it is due in` as the one line of `$SCR/t9-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/errors.py \
    src/soundtouch_watchdog/application/ports.py \
    src/soundtouch_watchdog/application/serve.py \
    src/soundtouch_watchdog/application/wifi_report.py \
    src/soundtouch_watchdog/adapters/config/watchdog.py \
    src/soundtouch_watchdog/adapters/memory/access_points.py \
    src/soundtouch_watchdog/adapters/memory/serve.py \
    src/soundtouch_watchdog/composition/__init__.py \
    tests/test_serve_wifi_report.py \
    tests/test_wifi_report_build.py \
    tests/wifi_samples.py
git -C "$WT" commit -F "$SCR/t9-msg.txt"
```

### Task 10: The command `wifi report`

The plain text for any stored days, and the same figures as JSON. A group is new to this program, so the wrapper that turns a refused configuration into an envelope learns to look into one.

**Files:**
- Modify: `src/soundtouch_watchdog/domain/wifi_report_text.py`
- Create: `src/soundtouch_watchdog/domain/wifi_report_window.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/__init__.py`
- Create: `src/soundtouch_watchdog/adapters/cli/commands/wifi.py`
- Modify: `src/soundtouch_watchdog/adapters/cli/root.py`
- Create: `src/soundtouch_watchdog/adapters/cli/wifi_report_json.py`
- Modify: `src/soundtouch_watchdog/composition/__init__.py`
- Test: `tests/test_cli_config_errors.py`
- Test: `tests/test_cli_wifi_report.py` (new)
- Test: `tests/test_wifi_report_window.py` (new)

**Skills:** none

**Interfaces:**
- Consumes: `build_report`, `wifi_report_config` (Task 9); `wifi_report_lines` (Task 4)
- Produces:
  - `windows_since(text, *, now, tz) -> tuple[DayWindow, ...]`; `yesterday(now, *, tz) -> date`; `AppServices.build_wifi_report`; `cli_wifi`

**Out of scope** - do NOT touch, though they look related:
- the other commands' output - the envelope of a plain command keeps its name.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- `_refusing_root_failures` is gone from `adapters/cli/root.py`.

- [ ] **Step 1: Write the tests**

Patch `tests/test_cli_config_errors.py`:

```diff
diff --git a/tests/test_cli_config_errors.py b/tests/test_cli_config_errors.py
index e89b73a..c9b4357 100644
--- a/tests/test_cli_config_errors.py
+++ b/tests/test_cli_config_errors.py
@@ -31,6 +31,7 @@ import subprocess
 import sys
 from typing import TYPE_CHECKING, Any
 
+import click
 import pydantic_core
 import pytest
 from lib_layered_config import Config, ConfigError, DeployPermissionsError, PermissionProblem
@@ -40,7 +41,7 @@ from soundtouch_watchdog.adapters import cli as cli_mod
 from soundtouch_watchdog.composition import AppServices, build_production, build_testing
 
 if TYPE_CHECKING:
-    from collections.abc import Callable
+    from collections.abc import Callable, Iterator
     from pathlib import Path
 
     from click.testing import CliRunner
@@ -70,6 +71,7 @@ NEEDS_CONFIG: dict[str, list[str]] = {
     "self-check": ["self-check"],
     "serve": ["serve"],
     "test-alert": ["test-alert"],
+    "wifi": ["wifi", "report"],
 }
 RUNS_WITHOUT_CONFIG: dict[str, list[str]] = {
     "config-deploy": ["config-deploy", "--target", "user"],
@@ -549,7 +551,23 @@ JSON_COMMANDS: dict[str, list[str]] = {
     "repair-reset": ["repair-reset", "--json"],
     "self-check": ["self-check", "--json"],
     "test-alert": ["test-alert", "--json"],
+    "wifi report": ["wifi", "report", "--json"],
 }
+
+
+def _commands(group: click.Group, above: str = "") -> Iterator[tuple[str, click.Command]]:
+    """Every command by the name it is typed with, a group's commands instead of the group."""
+    for name, command in group.commands.items():
+        if isinstance(command, click.Group):
+            yield from _commands(command, f"{above}{name} ")
+        else:
+            yield f"{above}{name}", command
+
+
+def _name_of(args: list[str]) -> str:
+    return next(name for name, typed in JSON_COMMANDS.items() if typed is args)
+
+
 LOG_REFUSED = "Unknown log level: 'LOUD'"
 
 
@@ -572,7 +590,7 @@ def test_every_json_command_is_listed() -> None:
     # Control: every command with a --json option is here, so none can drop out of the checks below.
     with_json = {
         name
-        for name, command in cli_mod.cli.commands.items()
+        for name, command in _commands(cli_mod.cli)
         if any("--json" in getattr(parameter, "opts", ()) for parameter in command.params)
     }
     assert with_json == set(JSON_COMMANDS)
@@ -584,7 +602,7 @@ def test_a_malformed_set_is_one_envelope_and_still_exit_2(cli_runner: CliRunner,
     result = cli_runner.invoke(cli_mod.cli, ["--set", "nonsense", *args], obj=build_testing)
     assert result.exit_code == 2, result.output
     envelope = _envelope(result.stdout)
-    assert (envelope["ok"], envelope["command"], envelope["error"]["kind"]) == (False, args[0], "usage")
+    assert (envelope["ok"], envelope["command"], envelope["error"]["kind"]) == (False, _name_of(args), "usage")
     assert "nonsense" in envelope["error"]["message"]
     assert [line for line in result.stderr.splitlines() if line.startswith("Error:")]
 
@@ -595,7 +613,7 @@ def test_logging_that_cannot_start_is_one_envelope_and_still_exit_78(cli_runner:
     result = cli_runner.invoke(cli_mod.cli, args, obj=_no_logging)
     assert result.exit_code == 78, result.output
     envelope = _envelope(result.stdout)
-    assert (envelope["ok"], envelope["command"], envelope["error"]["kind"]) == (False, args[0], "config")
+    assert (envelope["ok"], envelope["command"], envelope["error"]["kind"]) == (False, _name_of(args), "config")
     assert LOG_REFUSED in envelope["error"]["message"]
 
 
```

Create `tests/test_cli_wifi_report.py`:

```python
"""``wifi report``, run end to end over a real database: its text, its envelope and its exit codes."""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import date
from typing import TYPE_CHECKING, Any

import pydantic_core
import pytest
from lib_layered_config import Config
from wifi_samples import HALL_5, at

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, state_file
from soundtouch_watchdog.adapters.memory.serve import ServeDoubles
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.wifi import Sample, SshOutcome

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.os_linux

NOW = at("09:00", date(2026, 12, 5))


def _sample(ts: int) -> Sample:
    return Sample(
        device_id="F0F000000001",
        ts=ts,
        name="Speaker A",
        ip="192.0.2.21",
        reachable=True,
        ssh_outcome=SshOutcome.OK,
        connected=True,
        bssid=HALL_5.bssid,
        ssid="Example-SSID",
        freq_mhz=HALL_5.freq_mhz,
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
        took_ms=700,
    )


def _data(tmp_path: Path) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "alerts": {"site": "home", "timezone": "Europe/Vienna"},
            "state": {"directory": str(tmp_path / "state")},
        }
    }


def _database(tmp_path: Path, *minutes: int) -> Path:
    """The state directory as serve leaves it, with one sample at each of ``minutes``."""
    path = _state(tmp_path).parent / DB_FILE_NAME
    with WatchdogDb.open(path) as database:
        database.write_round([_sample(ts) for ts in minutes])
    return path


def _state(tmp_path: Path) -> Path:
    settings = load_watchdog_settings(_data(tmp_path))
    store = FileStateStore(state_file(settings.state), clock=FixedClock(NOW), create=True)
    with store.lock():
        store.save(store.load())
    return store.path


def _services(tmp_path: Path, doubles: ServeDoubles | None = None) -> Callable[[], AppServices]:
    config = Config(_data(tmp_path), {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(build_testing(now=NOW, doubles=doubles), get_config=get_config)


def _run(runner: CliRunner, tmp_path: Path, *args: str, doubles: ServeDoubles | None = None) -> Result:
    return runner.invoke(cli_mod.cli, ["wifi", "report", *args], obj=_services(tmp_path, doubles))


def _refusal(result: Result) -> tuple[bool, str, str]:
    envelope = pydantic_core.from_json(result.stdout)
    return envelope["ok"], envelope["command"], envelope["error"]["kind"]


def test_the_default_is_the_report_s_days_up_to_yesterday(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00"), at("08:01"))
    result = _run(cli_runner, tmp_path)
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("Wi-Fi per speaker and day on home, 2026-11-28 to 2026-12-04.\n")
    assert "Speaker A" in result.stdout
    assert "  2026-12-04  --------.---------------  lost 0  slow 0  links " in result.stdout


def test_days_and_since_choose_the_window(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00"))
    assert ", 2026-12-03 to 2026-12-04." in _run(cli_runner, tmp_path, "--days", "2").stdout
    assert ", 2026-12-02 to 2026-12-04." in _run(cli_runner, tmp_path, "--since", "2026-12-02T08:00").stdout


def test_the_envelope_holds_each_day_with_its_hours_and_events(cli_runner: CliRunner, tmp_path: Path) -> None:
    doubles = ServeDoubles()
    doubles.access_points.names[HALL_5.bssid] = "ap-hall"
    _database(tmp_path, at("08:00"))
    result = _run(cli_runner, tmp_path, "--days", "1", "--json", doubles=doubles)
    assert result.exit_code == 0, result.output
    envelope = pydantic_core.from_json(result.stdout)
    assert (envelope["ok"], envelope["command"], envelope["skipped"]) == (True, "wifi report", [])
    data = envelope["data"]
    assert data["access_points"] == {HALL_5.bssid: "ap-hall"}
    [speaker] = data["speakers"]
    [day] = speaker["days"]
    assert (speaker["name"], day["day"], day["samples"], day["expected"]) == ("Speaker A", "2026-12-04", 1, 1440)
    link = {"bssid": HALL_5.bssid, "freq_mhz": HALL_5.freq_mhz, "channel": HALL_5.channel}
    assert day["hours"][8] == {"hour": 8, "state": "ok", "median_dbm": -61, "link": link}
    assert day["dropouts"] == {"count": 0, "first": []}


def test_no_sample_in_the_days_is_exit_1(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00", date(2026, 11, 1)))
    result = _run(cli_runner, tmp_path)
    assert result.exit_code == 1, result.output
    assert "No sample was recorded in these days" in result.stdout
    as_json = _run(cli_runner, tmp_path, "--json")
    assert as_json.exit_code == 1
    assert pydantic_core.from_json(as_json.stdout)["ok"] is False


def test_no_database_yet_is_exit_2_and_none_is_made(cli_runner: CliRunner, tmp_path: Path) -> None:
    state = _state(tmp_path)
    result = _run(cli_runner, tmp_path, "--json")
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "store")
    assert "no database at" in result.stderr
    assert not (state.parent / DB_FILE_NAME).exists()


def test_a_database_a_newer_release_wrote_is_exit_2(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _database(tmp_path)
    connection = sqlite3.connect(path)
    connection.execute("INSERT INTO schema_version (version, applied_at) VALUES (99, 0)")
    connection.commit()
    connection.close()
    result = _run(cli_runner, tmp_path, "--json")
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "store")
    assert "newer than" in result.stderr


def test_a_file_that_is_no_database_is_exit_2(cli_runner: CliRunner, tmp_path: Path) -> None:
    path = _state(tmp_path).parent / DB_FILE_NAME
    path.write_bytes(b"no database at all" * 100)
    result = _run(cli_runner, tmp_path)
    assert result.exit_code == 2, result.output
    assert "the Wi-Fi store refused (damaged)" in result.stderr


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (("--since", "soon"), "--since: 'soon' is no ISO date such as 2026-12-01 or 2026-12-01T14:00"),
        (("--since", "2026-12-05"), "--since: '2026-12-05' is not before today: the report ends at today's midnight"),
        (("--since", "2026-12-01", "--days", "2"), "--since: give --since or --days, not both"),
    ],
)
def test_a_start_that_gives_no_days_is_exit_2(
    cli_runner: CliRunner, tmp_path: Path, args: tuple[str, ...], says: str
) -> None:
    _database(tmp_path, at("08:00"))
    result = _run(cli_runner, tmp_path, *args, "--json")
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "usage")
    assert f"Error: {says}" in result.stderr


def test_without_a_state_file_it_is_a_configuration_to_fix(cli_runner: CliRunner, tmp_path: Path) -> None:
    result = _run(cli_runner, tmp_path, "--json")
    assert result.exit_code == 78, result.output
    assert _refusal(result) == (False, "wifi report", "config")


def test_a_failure_of_the_command_itself_is_exit_2(cli_runner: CliRunner, tmp_path: Path) -> None:
    _database(tmp_path, at("08:00"))
    services = _services(tmp_path)

    def broken() -> AppServices:
        def build(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("boom")

        return dataclasses.replace(services(), build_wifi_report=build)

    result = cli_runner.invoke(cli_mod.cli, ["wifi", "report", "--json"], obj=broken)
    assert result.exit_code == 2, result.output
    assert _refusal(result) == (False, "wifi report", "internal")
```

Create `tests/test_wifi_report_window.py`:

```python
"""The days ``wifi report --since`` covers, and how a cut first day reads in the text."""

from __future__ import annotations

from datetime import UTC, date

import pytest
from wifi_samples import DAY, SPEAKER, VIENNA, at, lost, reading

from soundtouch_watchdog.domain.wifi_fold import FoldRules, fold_speaker
from soundtouch_watchdog.domain.wifi_report import DayWindow, SignalLimits, WifiReport, day_windows
from soundtouch_watchdog.domain.wifi_report_text import wifi_report_lines
from soundtouch_watchdog.domain.wifi_report_window import SinceRefusedError, windows_since, yesterday

pytestmark = pytest.mark.os_agnostic

NOW = at("09:00", date(2026, 12, 5))


def test_a_date_starts_at_its_midnight_and_ends_at_today_s() -> None:
    assert windows_since("2026-12-03", now=NOW, tz=VIENNA) == day_windows(DAY, days=2, tz=VIENNA)


@pytest.mark.parametrize("text", ["2026-12-03T14:59", "2026-12-03 14:00", "2026-12-03T13:30+00:00"])
def test_a_time_cuts_the_first_day_at_its_full_hour(text: str) -> None:
    first, second = windows_since(text, now=NOW, tz=VIENNA)
    whole, yesterdays = day_windows(DAY, days=2, tz=VIENNA)
    assert first == DayWindow(day=whole.day, start=at("14:00", whole.day), end=whole.end)
    assert second == yesterdays


def test_a_time_after_the_clock_was_set_back_is_cut_at_the_hour_it_falls_in() -> None:
    # 25 October 2026, a day of 25 hours: 14:00 is its sixteenth hour.
    first, *_ = windows_since("2026-10-25T14:20", now=NOW, tz=VIENNA)
    assert first.start == at("14:00", date(2026, 10, 25))
    assert first.hours == 10


@pytest.mark.parametrize("text", ["yesterday", "", "2026-13-01", "0001-01-01T00:00", "9999-12-31T23:59:59-12:00"])
def test_what_is_no_date_is_refused(text: str) -> None:
    with pytest.raises(SinceRefusedError, match=r"is no ISO date such as|days back|not before today"):
        windows_since(text, now=NOW, tz=VIENNA)


def test_today_is_refused_and_yesterday_is_the_shortest_window() -> None:
    with pytest.raises(SinceRefusedError, match="'2026-12-05' is not before today"):
        windows_since("2026-12-05", now=NOW, tz=VIENNA)
    assert len(windows_since("2026-12-04", now=NOW, tz=VIENNA)) == 1


def test_a_year_is_the_longest_window() -> None:
    assert len(windows_since("2025-12-05", now=NOW, tz=VIENNA)) == 365
    with pytest.raises(SinceRefusedError, match="more than 365 days back"):
        windows_since("2025-12-04", now=NOW, tz=VIENNA)


def test_yesterday_is_the_local_day() -> None:
    assert yesterday(at("00:30", date(2026, 12, 5)), tz=VIENNA) == DAY
    assert yesterday(at("00:30", date(2026, 12, 5)), tz=UTC) == date(2026, 12, 3)


def test_the_letters_of_a_cut_first_day_stay_under_their_hours() -> None:
    windows = windows_since("2026-12-03T22:00", now=NOW, tz=VIENNA)
    first = windows[0].day
    seen = [lost(at("22:00", first)), reading(at("23:00", first)), reading(at("00:00"))]
    speaker = fold_speaker(SPEAKER, seen, rules=FoldRules(windows=windows, interval_s=60, tz=VIENNA))
    assert speaker is not None
    lines = wifi_report_lines(
        WifiReport(site="home", interval_s=60, limits=SignalLimits(), windows=windows, speakers=(speaker,))
    )
    assert f"  2026-12-03  {' ' * 22}D.  lost 1  slow 0" in "\n".join(lines)
    assert f"  2026-12-04  .{'-' * 23}  lost 0  slow 0" in "\n".join(lines)
    assert not any("23 or 25 letters" in line for line in lines)
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_cli_config_errors.py tests/test_cli_wifi_report.py tests/test_wifi_report_window.py`

Expected (measured with the tests alone on the task before):

```text
ERROR tests/test_wifi_report_window.py
FAILED tests/test_cli_config_errors.py::test_a_command_that_reads_the_config_refuses_with_exit_78[broken-file-wifi]
FAILED tests/test_cli_config_errors.py::test_a_command_that_reads_the_config_refuses_with_exit_78[unreadable-file-wifi]
FAILED tests/test_cli_config_errors.py::test_a_malformed_set_is_one_envelope_and_still_exit_2[wifi report]
FAILED tests/test_cli_config_errors.py::test_a_non_utf8_env_file_is_a_configuration_error_naming_the_file[wifi]
FAILED tests/test_cli_config_errors.py::test_every_command_is_classified
... 14 more
19 failed, 166 passed, 1 error
```

- [ ] **Step 3: Write the code**

Patch `src/soundtouch_watchdog/domain/wifi_report_text.py`:

```diff
diff --git a/src/soundtouch_watchdog/domain/wifi_report_text.py b/src/soundtouch_watchdog/domain/wifi_report_text.py
index b97c3da..036c917 100644
--- a/src/soundtouch_watchdog/domain/wifi_report_text.py
+++ b/src/soundtouch_watchdog/domain/wifi_report_text.py
@@ -49,7 +49,7 @@ def wifi_report_lines(report: WifiReport) -> list[str]:
     """
     first, last = report.windows[0].day, report.windows[-1].day
     lines = [f"Wi-Fi per speaker and day on {report.site}, {first} to {last}.", "", *_LEGEND]
-    if any(window.hours != _USUAL_HOURS for window in report.windows):
+    if any(_clock_changed(day) for speaker in report.speakers[:1] for day in speaker.days):
         lines.append(_CLOCK_CHANGED)
     if not report.speakers:
         return [*lines, "", "No sample was recorded in these days: is Wi-Fi sampling running?"]
@@ -59,6 +59,15 @@ def wifi_report_lines(report: WifiReport) -> list[str]:
     return [*lines, "", *_table(report)]
 
 
+def _hours_before(day: DayRow) -> int:
+    # The clock hours a cut first day leaves out, so its letters stay under their hours.
+    return day.cells[0].hour
+
+
+def _clock_changed(day: DayRow) -> bool:
+    return _hours_before(day) + day.window.hours != _USUAL_HOURS
+
+
 def _access_points(report: WifiReport) -> list[str]:
     used = {link.bssid for speaker in report.speakers for day in speaker.days for link in (s.link for s in day.links)}
     named = [f"{bssid[-2:]} = {name}" for bssid, name in sorted(report.access_points.items()) if bssid in used]
@@ -70,7 +79,8 @@ def _speaker_lines(speaker: SpeakerReport, report: WifiReport) -> list[str]:
     lost, silent = (max(len(str(n)) for n in counts) for counts in _counts(newest_first))
     lines = [speaker.name, _HOURS_HEAD]
     for day in newest_first:
-        letters = "".join(_LETTERS[cell.state] for cell in day.cells).ljust(_USUAL_HOURS)
+        letters = "".join(_LETTERS[cell.state] for cell in day.cells)
+        letters = f"{' ' * _hours_before(day)}{letters}".ljust(_USUAL_HOURS)
         lines.append(
             f"  {day.window.day}  {letters}  lost {day.lost:<{lost}}  slow {day.silent:<{silent}}  {_links(day)}"
         )
```

Create `src/soundtouch_watchdog/domain/wifi_report_window.py`:

```python
"""The days a report asked for on the command line covers: whole local days, the first one perhaps cut."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Final

from .wifi import HOUR_S
from .wifi_report import day_windows

if TYPE_CHECKING:
    from datetime import date

    from .wifi_report import DayWindow

__all__ = ["REPORT_DAYS_MAX", "SinceRefusedError", "windows_since", "yesterday"]

#: The most days one report covers: the longest a sample is kept (``retention_days``).
REPORT_DAYS_MAX: Final = 365


class SinceRefusedError(ValueError):
    """The start asked for gives no window: no date, not before today, or too far back."""


def yesterday(now: int, *, tz: tzinfo | None) -> date:
    """The last complete local day at ``now``.

    Examples:
        >>> from datetime import UTC
        >>> str(yesterday(86_400, tz=UTC))
        '1970-01-01'
    """
    return datetime.fromtimestamp(now, tz=tz).date() - timedelta(days=1)


def windows_since(text: str, *, now: int, tz: tzinfo | None) -> tuple[DayWindow, ...]:
    """The days from ``text`` up to today's midnight, oldest first.

    A time cuts the first day, at the full hour it falls in: the report's cells are hours.

    Args:
        text: An ISO date, or an ISO date and time; read in ``tz`` unless it names its own offset.
        now: Epoch seconds.
        tz: The zone the days are cut in; ``None`` for the host's own.

    Returns:
        One window per day.

    Raises:
        SinceRefusedError: ``text`` is no such date, is not before today's midnight, or lies more
            than :data:`REPORT_DAYS_MAX` days back.

    Examples:
        >>> from datetime import UTC
        >>> now = int(datetime(2026, 12, 5, 9, tzinfo=UTC).timestamp())
        >>> [(str(w.day), w.hours) for w in windows_since("2026-12-03T22:30", now=now, tz=UTC)]
        [('2026-12-03', 2), ('2026-12-04', 24)]
    """
    since = _moment(text, tz)
    last = yesterday(now, tz=tz)
    first = datetime.fromtimestamp(since, tz=tz).date()
    days = (last - first).days + 1
    if days < 1:
        raise SinceRefusedError(f"{text!r} is not before today: the report ends at today's midnight")
    if days > REPORT_DAYS_MAX:
        raise SinceRefusedError(f"{text!r} is more than {REPORT_DAYS_MAX} days back")
    cut, *rest = day_windows(last, days=days, tz=tz)
    return (replace(cut, start=cut.start + (since - cut.start) // HOUR_S * HOUR_S), *rest)


def _moment(text: str, tz: tzinfo | None) -> int:
    try:
        read = datetime.fromisoformat(text)
        moment = read if read.tzinfo is not None else read.replace(tzinfo=tz)
        since = int(moment.timestamp())
        datetime.fromtimestamp(since, tz=tz)
    except ValueError, OverflowError, OSError:
        # A date near either end of the calendar has no timestamp on every platform.
        raise SinceRefusedError(f"{text!r} is no ISO date such as 2026-12-01 or 2026-12-01T14:00") from None
    return since
```

Patch `src/soundtouch_watchdog/application/ports.py`:

```diff
diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index 3f880c7..0932d59 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -32,7 +32,7 @@ if TYPE_CHECKING:
     from ..domain.repair_types import AdoptAttempt, RepairWrite
     from ..domain.wedge_repair import PressAttempt
     from ..domain.wifi import RoundWritten, Sample, StoredWifiSet, WifiSetEntry, WifiSpeaker
-    from ..domain.wifi_report import Reading
+    from ..domain.wifi_report import DayWindow, Reading, WifiReport
     from .accept import AcceptOutcome, AcceptRequest
     from .install_ports import InstallPorts
     from .release_speaker import ReleaseOutcome, ReleaseRequest
@@ -483,6 +483,12 @@ class MakeWifiReporter(Protocol):
     def __call__(self, settings: WatchdogSettings, /, *, db_path: Path) -> WifiReporter: ...
 
 
+class BuildWifiReport(Protocol):
+    """The Wi-Fi report over ``windows``, from the samples ``serve`` stored beside the state file."""
+
+    def __call__(self, settings: WatchdogSettings, /, *, windows: Sequence[DayWindow]) -> WifiReport: ...
+
+
 class AccessPointNames(Protocol):
     """Find names for radio addresses on this host's own network."""
 
```

Patch `src/soundtouch_watchdog/adapters/cli/commands/__init__.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/cli/commands/__init__.py b/src/soundtouch_watchdog/adapters/cli/commands/__init__.py
index d72fee0..0430aa8 100644
--- a/src/soundtouch_watchdog/adapters/cli/commands/__init__.py
+++ b/src/soundtouch_watchdog/adapters/cli/commands/__init__.py
@@ -10,7 +10,7 @@ Contents:
     * The watchdog's commands from :mod:`.check`, :mod:`.serve`, :mod:`.accept`,
       :mod:`.alert_trial` (``test-alert``), :mod:`.mail_preview` (``mail-preview``), :mod:`.self_check`,
       :mod:`.repair` (``repair``), :mod:`.repair_reset` (``repair-reset``), :mod:`.release_speaker`
-      (``release-speaker``) and :mod:`.install_service`
+      (``release-speaker``), :mod:`.wifi` (``wifi report``) and :mod:`.install_service`
 """
 
 from __future__ import annotations
@@ -28,6 +28,7 @@ from .repair import cli_repair
 from .repair_reset import cli_repair_reset
 from .self_check import cli_self_check
 from .serve import cli_serve
+from .wifi import cli_wifi
 
 __all__ = [
     "cli_accept",
@@ -47,4 +48,5 @@ __all__ = [
     "cli_send_notification",
     "cli_serve",
     "cli_test_alert",
+    "cli_wifi",
 ]
```

Create `src/soundtouch_watchdog/adapters/cli/commands/wifi.py`:

```python
"""The wifi commands: ``wifi report`` prints the Wi-Fi report of any stored days."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import lib_log_rich.runtime
import rich_click as click

from soundtouch_watchdog.application.check import CheckVerdict
from soundtouch_watchdog.domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    WifiStoreError,
)
from soundtouch_watchdog.domain.text import exception_text
from soundtouch_watchdog.domain.wifi_report import day_windows
from soundtouch_watchdog.domain.wifi_report_text import wifi_report_lines
from soundtouch_watchdog.domain.wifi_report_window import (
    REPORT_DAYS_MAX,
    SinceRefusedError,
    windows_since,
    yesterday,
)

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..json_output import terminal_json
from ..refusal import refuse, refuse_crash
from ..state_file import StateFileCheck
from ..typed_click import option
from ..watchdog_settings import SettingsChecks, settings_or_exit
from ..wifi_report_json import wifi_report_json

if TYPE_CHECKING:
    from collections.abc import Sequence

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.domain.wifi_report import DayWindow, WifiReport

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_wifi"]

_COMMAND = "wifi report"
_ONE_START = "give --since or --days, not both"
_STORE_REFUSALS = (DatabaseMissingError, DatabaseNewerError, DatabaseOlderError, SqliteTooOldError, WifiStoreError)


@click.group("wifi", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_wifi() -> None:
    """Look at the Wi-Fi samples serve stores while [watchdog.wifi] enabled is on."""


@cli_wifi.command("report", context_settings=CLICK_CONTEXT_SETTINGS)
@option("--since", "since", default=None, metavar="DATE", help="Start here: an ISO date, or a date and time.")
@option(
    "--days",
    "days",
    type=click.IntRange(1, REPORT_DAYS_MAX),
    default=None,
    help="Cover this many complete days (default: report_days of the settings).",
)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the text.")
@click.pass_context
def cli_wifi_report(ctx: click.Context, since: str | None, days: int | None, as_json: bool) -> None:
    """Print the Wi-Fi report serve mails every day, for the days you name.

    It covers complete local days (alerts.timezone) and ends at today's midnight: the last
    report_days days, the last --days days, or everything from --since on. A time in --since cuts
    the first day at the full hour. Days older than retention_days are deleted and show as days
    without samples. It reads the samples and changes nothing; names of access points come from
    the settings and the network, as in the mail. Run it as the user serve runs as.

    Exit codes: 0 printed, with samples, 1 no sample in these days, 2 could not tell (no database
    yet, one it cannot read or a newer release wrote, a --since that gives no days, or the command
    itself failed), 75 the resolver could not answer for repair.speaker_service_url's name now (try
    again later), 78 configuration (including no state file, or one another user owns).
    """
    cli_ctx = get_cli_context(ctx)
    checks = SettingsChecks(refused=(StateFileCheck(cli_ctx, command=_COMMAND),))
    settings = settings_or_exit(ctx, cli_ctx, command=_COMMAND, as_json=as_json, checks=checks)
    try:
        windows = _windows(settings, since=since, days=days, now=cli_ctx.services.now())
    except SinceRefusedError as exc:
        refuse(
            ctx,
            f"--since: {exception_text(exc)}",
            kind="usage",
            code=CheckVerdict.UNKNOWN,
            as_json=as_json,
            command=_COMMAND,
        )
    report = _report_or_exit(ctx, cli_ctx, settings, windows, as_json=as_json)
    safe_console.echo(terminal_json(_envelope(report)) if as_json else _text(report))
    ctx.exit(ExitCode.SUCCESS if report.speakers else CheckVerdict.FINDINGS)


def _windows(settings: WatchdogSettings, *, since: str | None, days: int | None, now: int) -> Sequence[DayWindow]:
    tz = settings.alerts.zone()
    if since is None:
        return day_windows(yesterday(now, tz=tz), days=days or settings.wifi.report_days, tz=tz)
    if days is not None:
        raise SinceRefusedError(_ONE_START)
    return windows_since(since, now=now, tz=tz)


def _report_or_exit(
    ctx: click.Context, cli_ctx: CLIContext, settings: WatchdogSettings, windows: Sequence[DayWindow], *, as_json: bool
) -> WifiReport:
    try:
        with lib_log_rich.runtime.bind(job_id="cli-wifi-report", extra={"command": _COMMAND}):
            return cli_ctx.services.build_wifi_report(settings, windows=windows)
    except _STORE_REFUSALS as exc:
        logger.error("%s refused", _COMMAND, extra={"error": exception_text(exc)})
        refuse(ctx, exception_text(exc), kind="store", code=CheckVerdict.UNKNOWN, as_json=as_json, command=_COMMAND)
    except Exception as exc:
        refuse_crash(ctx, exc, command=_COMMAND, as_json=as_json, show_traceback=cli_ctx.traceback)


def _text(report: WifiReport) -> str:
    # Per line: the stripper takes the line breaks too.
    return "\n".join(safe_console.strip_control_characters(line) for line in wifi_report_lines(report))


def _envelope(report: WifiReport) -> dict[str, Any]:
    return {"ok": bool(report.speakers), "command": _COMMAND, "data": wifi_report_json(report), "skipped": []}
```

Patch `src/soundtouch_watchdog/adapters/cli/root.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/cli/root.py b/src/soundtouch_watchdog/adapters/cli/root.py
index d9fa6d4..ffe1e9f 100644
--- a/src/soundtouch_watchdog/adapters/cli/root.py
+++ b/src/soundtouch_watchdog/adapters/cli/root.py
@@ -154,8 +154,13 @@ def _refusing_root_failures(command: click.Command) -> click.Command:
     Applied to every command as it is registered, so none can run on a configuration that
     ignored its ``--set``. ``--help`` is eager and answers during option parsing, before this
     runs, so help works for every command whatever the root met. A command with ``--json``
-    gets its refusal as the envelope when ``--json`` was given.
+    gets its refusal as the envelope when ``--json`` was given. A group is judged by its commands:
+    each of them is wrapped, and is named as it was typed after the program's name.
     """
+    if isinstance(command, click.Group):
+        for grouped in command.commands.values():
+            _refusing_root_failures(grouped)
+        return command
     body = command.callback
     if body is None:
         return command
@@ -165,7 +170,7 @@ def _refusing_root_failures(command: click.Command) -> click.Command:
     def refusing_first(*args: object, **kwargs: object) -> object:
         ctx = get_current_context()
         as_json = json_flag is not None and bool(ctx.params.get(json_flag))
-        name = ctx.info_name or command.name or ""
+        name = _typed_name(ctx)
         refuse_startup_failure(ctx, get_cli_context(ctx), command=name, as_json=as_json)
         return body(*args, **kwargs)
 
@@ -173,6 +178,15 @@ def _refusing_root_failures(command: click.Command) -> click.Command:
     return command
 
 
+def _typed_name(ctx: click.Context) -> str:
+    # "check", or "wifi report" for a command of a group: every name below the program's own.
+    names: list[str] = []
+    while ctx.parent is not None:
+        names.append(ctx.info_name or "")
+        ctx = ctx.parent
+    return " ".join(reversed(names))
+
+
 def _loaded(
     services: AppServices,
     *,
@@ -217,6 +231,7 @@ def _register_commands() -> None:
         cli_send_notification,
         cli_serve,
         cli_test_alert,
+        cli_wifi,
     )
 
     for cmd in (
@@ -234,6 +249,7 @@ def _register_commands() -> None:
         cli_repair,
         cli_repair_reset,
         cli_release_speaker,
+        cli_wifi,
         cli_install_service,
         cli_send_email,
         cli_send_notification,
```

Create `src/soundtouch_watchdog/adapters/cli/wifi_report_json.py`:

```python
"""The Wi-Fi report as ``wifi report --json`` prints it: every speaker's days, hours and events."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from soundtouch_watchdog.domain.wifi_report import (
        DayRow,
        DayWindow,
        HourCell,
        Link,
        LinkChange,
        Span,
        SpeakerReport,
        WifiReport,
    )

__all__ = ["wifi_report_json"]


def wifi_report_json(report: WifiReport) -> dict[str, Any]:
    """The report's data, its counts in samples (``sample_interval_s`` apart), its times epoch seconds.

    Examples:
        >>> from soundtouch_watchdog.domain.wifi_report import SignalLimits, WifiReport
        >>> empty = WifiReport(site="home", interval_s=60, limits=SignalLimits(), windows=())
        >>> wifi_report_json(empty)["speakers"]
        []
    """
    return {
        "site": report.site,
        "sample_interval_s": report.interval_s,
        "days": [_window(window) for window in report.windows],
        "access_points": dict(report.access_points),
        "speakers": [_speaker(speaker) for speaker in report.speakers],
    }


def _window(window: DayWindow) -> dict[str, Any]:
    return {"day": str(window.day), "start": window.start, "end": window.end}


def _speaker(speaker: SpeakerReport) -> dict[str, Any]:
    return {"device_id": speaker.device_id, "name": speaker.name, "days": [_day(day) for day in speaker.days]}


def _day(day: DayRow) -> dict[str, Any]:
    return {
        "day": str(day.window.day),
        "samples": day.samples,
        "expected": day.expected,
        "lost": day.lost,
        "not_reachable": day.silent,
        "no_login": day.no_login,
        "tx_failed": day.tx_failed,
        "counter_resets": day.resets,
        "median_dbm": day.median_dbm,
        "weakest_dbm": day.weakest_dbm,
        "links": [{**_link(share.link), "samples": share.samples} for share in day.links],
        "hours": [_cell(cell) for cell in day.cells],
        "dropouts": {"count": day.lost_span_count, "first": [_span(span) for span in day.lost_spans]},
        "silences": {"count": day.silent_span_count, "first": [_span(span) for span in day.silent_spans]},
        "link_changes": {"count": day.change_count, "first": [_change(change) for change in day.changes]},
        "login_error": day.login_error,
    }


def _link(link: Link) -> dict[str, Any]:
    return {"bssid": link.bssid, "freq_mhz": link.freq_mhz, "channel": link.channel}


def _cell(cell: HourCell) -> dict[str, Any]:
    return {
        "hour": cell.hour,
        "state": cell.state.value,
        "median_dbm": cell.median_dbm,
        "link": None if cell.link is None else _link(cell.link),
    }


def _span(span: Span) -> dict[str, Any]:
    return {"at": span.ts, "minutes": span.minutes, "lost": span.lost, "not_reachable": span.silent}


def _change(change: LinkChange) -> dict[str, Any]:
    return {"at": change.ts, "before": _link(change.before), "after": _link(change.after)}
```

Patch `src/soundtouch_watchdog/composition/__init__.py`:

```diff
diff --git a/src/soundtouch_watchdog/composition/__init__.py b/src/soundtouch_watchdog/composition/__init__.py
index 3f9d146..691d9b0 100644
--- a/src/soundtouch_watchdog/composition/__init__.py
+++ b/src/soundtouch_watchdog/composition/__init__.py
@@ -26,6 +26,7 @@ from ..adapters.config.watchdog import (
     pass_budget,
     pass_config,
     serve_config,
+    state_file,
     state_lock_wait_s,
     wifi_report_config,
 )
@@ -61,7 +62,7 @@ from ..application.repair_command import RepairCommandConfig, run_repair_command
 from ..application.repair_reset import ResetConfig, run_repair_reset
 from ..application.sampler import Sampler, SamplerConfig, SamplerPorts
 from ..application.serve import ServeLoop, ServePorts, ServeSeams
-from ..application.wifi_report import WifiReporter, WifiReportPorts
+from ..application.wifi_report import WifiReporter, WifiReportPorts, build_report
 
 # Static conformance assertions - pyright verifies that each adapter function
 # structurally satisfies its corresponding Protocol at type-check time.
@@ -82,6 +83,7 @@ if TYPE_CHECKING:
     from ..application.ports import (
         AccessPointNames,
         BuildServeLoop,
+        BuildWifiReport,
         CheckLoggingConfig,
         Clock,
         ClockSetter,
@@ -123,6 +125,7 @@ if TYPE_CHECKING:
     from ..application.release_speaker import ReleaseOutcome, ReleaseRequest
     from ..application.repair_command import RepairCommandOutcome, RepairCommandRequest
     from ..application.repair_reset import ResetOutcome, ResetRequest
+    from ..domain.wifi_report import DayWindow, WifiReport
 
     _assert_get_config: GetConfig = get_config
     _assert_get_default_config_path: GetDefaultConfigPath = get_default_config_path
@@ -152,7 +155,8 @@ class AppServices:
     the last pass); ``make_heartbeat`` builds the dead-man heartbeat for settings that name one;
     ``probe_state_access`` proves whether this user may write the state; ``install_ports`` is
     every side effect of ``install-service`` (systemctl, systemd-run, the user database, the unit's
-    files) and the host facts it decides on; ``which`` finds a program as this user's ``PATH``
+    files) and the host facts it decides on; ``build_wifi_report`` builds the Wi-Fi report of any
+    stored days (``wifi report``); ``which`` finds a program as this user's ``PATH``
     does (``self-check`` asks it for the clock repair's ssh); ``who_runs`` names who runs a command
     (``repair-reset`` logs and prints it).
     """
@@ -179,6 +183,7 @@ class AppServices:
     make_heartbeat: MakeHeartbeat
     probe_state_access: ProbeStateAccess
     install_ports: MakeInstallPorts
+    build_wifi_report: BuildWifiReport
     which: Which
     who_runs: WhoRuns
 
@@ -425,9 +430,27 @@ def wifi_reporter_for(
     Returns:
         The reporter; nothing was read yet.
     """
+    return WifiReporter(wifi_report_config(settings), _wifi_report_ports(settings, db_path=db_path, names=names))
+
+
+def wifi_report_builder(*, names: AccessPointNames | None = None) -> BuildWifiReport:
+    """Build the ``build_wifi_report`` port: the report of any days, from the database beside the state file.
+
+    Args:
+        names: Looks access points up; this host's own network when ``None``.
+    """
+
+    def build(settings: WatchdogSettings, /, *, windows: Sequence[DayWindow]) -> WifiReport:
+        db_path = state_file(settings.state).parent / DB_FILE_NAME
+        ports = _wifi_report_ports(settings, db_path=db_path, names=names)
+        return build_report(wifi_report_config(settings), ports, windows=windows)
+
+    return build
+
+
+def _wifi_report_ports(settings: WatchdogSettings, *, db_path: Path, names: AccessPointNames | None) -> WifiReportPorts:
     looked_up = (names or NetworkNames()) if settings.wifi.access_point_dns else None
-    ports = WifiReportPorts(open_samples=lambda: WatchdogDb.open(db_path, read_only=True), names=looked_up)
-    return WifiReporter(wifi_report_config(settings), ports)
+    return WifiReportPorts(open_samples=lambda: WatchdogDb.open(db_path, read_only=True), names=looked_up)
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -609,6 +632,7 @@ def build_production() -> AppServices:
         make_heartbeat=HttpHeartbeat,
         probe_state_access=probe_state_access,
         install_ports=production_install_ports,
+        build_wifi_report=wifi_report_builder(),
         which=shutil.which,
         who_runs=this_user,
     )
@@ -773,6 +797,7 @@ def build_testing(
         probe_state_access=probe_state_access,
         # A host that is neither Linux nor root: no test reaches systemctl or systemd-run by default.
         install_ports=install_ports_in_memory,
+        build_wifi_report=wifi_report_builder(names=made.access_points),
         # Finds no program: a test that needs one hands its own KnownPrograms.
         which=KnownPrograms(),
         # The real naming, read from this process: a test that needs a user with no name hands its own.
@@ -807,6 +832,7 @@ __all__ = [
     "serve_loop_builder",
     "site_opener",
     "state_store_opener",
+    "wifi_report_builder",
     "wifi_reporter_for",
     "writer_for",
 ]
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_cli_config_errors.py tests/test_cli_wifi_report.py tests/test_wifi_report_window.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `203 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t10.json`:

```json
{
 "tests": [
  "tests/test_cli_wifi_report.py",
  "tests/test_wifi_report_window.py",
  "tests/test_cli_config_errors.py"
 ],
 "arms": [
  {
   "label": "today is taken",
   "file": "src/soundtouch_watchdog/domain/wifi_report_window.py",
   "old": "if days < 1:",
   "new": "if days < 0:"
  },
  {
   "label": "no longest window",
   "file": "src/soundtouch_watchdog/domain/wifi_report_window.py",
   "old": "if days > REPORT_DAYS_MAX:",
   "new": "if False:"
  },
  {
   "label": "cut at the minute",
   "file": "src/soundtouch_watchdog/domain/wifi_report_window.py",
   "old": "(since - cut.start) // HOUR_S * HOUR_S",
   "new": "(since - cut.start)"
  },
  {
   "label": "letters of a cut day at the left",
   "file": "src/soundtouch_watchdog/domain/wifi_report_text.py",
   "old": "{' ' * _hours_before(day)}{letters}",
   "new": "{letters}"
  },
  {
   "label": "clock note for a cut day",
   "file": "src/soundtouch_watchdog/domain/wifi_report_text.py",
   "old": "return _hours_before(day) + day.window.hours != _USUAL_HOURS",
   "new": "return day.window.hours != _USUAL_HOURS"
  },
  {
   "label": "both starts taken",
   "file": "src/soundtouch_watchdog/adapters/cli/commands/wifi.py",
   "old": "    if days is not None:\n        raise SinceRefusedError(_ONE_START)\n",
   "new": ""
  },
  {
   "label": "no samples is exit 0",
   "file": "src/soundtouch_watchdog/adapters/cli/commands/wifi.py",
   "old": "ExitCode.SUCCESS if report.speakers else CheckVerdict.FINDINGS",
   "new": "ExitCode.SUCCESS"
  },
  {
   "label": "a missing state file unnoticed",
   "file": "src/soundtouch_watchdog/adapters/cli/commands/wifi.py",
   "old": "checks = SettingsChecks(refused=(StateFileCheck(cli_ctx, command=_COMMAND),))",
   "new": "checks = SettingsChecks()"
  },
  {
   "label": "the group is wrapped like a command",
   "file": "src/soundtouch_watchdog/adapters/cli/root.py",
   "old": "    if isinstance(command, click.Group):\n        for grouped in command.commands.values():\n            _refusing_root_failures(grouped)\n        return command\n",
   "new": ""
  },
  {
   "label": "the command is named without its group",
   "file": "src/soundtouch_watchdog/adapters/cli/root.py",
   "old": "return \" \".join(reversed(names))",
   "new": "return names[0]"
  },
  {
   "label": "the service's own report days unused",
   "file": "src/soundtouch_watchdog/adapters/cli/commands/wifi.py",
   "old": "days or settings.wifi.report_days",
   "new": "days or 1"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t10.json" --python .venv/bin/python --timeout 120`

Expected: 11 of 11 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(cli): print the Wi-Fi report of any stored days` as the one line of `$SCR/t10-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/domain/wifi_report_text.py \
    src/soundtouch_watchdog/domain/wifi_report_window.py \
    src/soundtouch_watchdog/application/ports.py \
    src/soundtouch_watchdog/adapters/cli/commands/__init__.py \
    src/soundtouch_watchdog/adapters/cli/commands/wifi.py \
    src/soundtouch_watchdog/adapters/cli/root.py \
    src/soundtouch_watchdog/adapters/cli/wifi_report_json.py \
    src/soundtouch_watchdog/composition/__init__.py \
    tests/test_cli_config_errors.py \
    tests/test_cli_wifi_report.py \
    tests/test_wifi_report_window.py
git -C "$WT" commit -F "$SCR/t10-msg.txt"
```

### Task 11: The report in `mail-preview`

Three pages of made-up readings: a usual week, the worst week, and a report under alerts. The worst case that `--send` mails holds the worst week too.

**Files:**
- Modify: `src/soundtouch_watchdog/application/mail_preview.py`
- Create: `src/soundtouch_watchdog/application/wifi_preview.py`
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/mail_preview.py`
- Test: `tests/test_cli_mail_preview.py`

**Skills:** none

**Interfaces:**
- Consumes: `with_wifi_report`, `fold_speaker`, `yesterday`
- Produces:
  - `usual_report(speakers, *, site, now, tz)`, `worst_report(...)` in `application/wifi_preview.py`

**Out of scope** - do NOT touch, though they look related:
- the made-up speakers of `mail_preview.py` - their long names are the test.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- a page passes 80,000 bytes.

- [ ] **Step 1: Write the tests**

Patch `tests/test_cli_mail_preview.py`:

```diff
diff --git a/tests/test_cli_mail_preview.py b/tests/test_cli_mail_preview.py
index a85211e..a29f242 100644
--- a/tests/test_cli_mail_preview.py
+++ b/tests/test_cli_mail_preview.py
@@ -10,6 +10,7 @@ import dataclasses
 import json
 import logging
 import re
+from datetime import UTC
 from html.parser import HTMLParser
 from typing import TYPE_CHECKING, Any, NoReturn
 
@@ -20,6 +21,7 @@ from lib_layered_config import Config
 from soundtouch_watchdog.adapters import cli as cli_mod
 from soundtouch_watchdog.adapters.memory.serve import SpyNotifier
 from soundtouch_watchdog.adapters.notifiers.email import html_renderer
+from soundtouch_watchdog.adapters.notifiers.html_mail import PAGE_BYTES
 from soundtouch_watchdog.application.mail_preview import (
     PreviewContext,
     Sample,
@@ -54,6 +56,9 @@ KINDS = [
     "site-unreachable",
     "held-back",
     "test-alert",
+    "wifi-report",
+    "wifi-report-worst-case",
+    "wifi-report-with-alerts",
     "worst-case",
 ]
 
@@ -230,6 +235,27 @@ def test_the_kinds_main_added_have_pages_of_their_own() -> None:
     assert "Repair: dry-run" in pages["dry-run-repair"]
 
 
+def test_the_wifi_pages_hold_every_hour_state_the_event_cap_and_a_report_under_alerts() -> None:
+    context = PreviewContext(site="home", host="pi", now=NOW, tz=UTC, account_ending_chars=4)
+    samples = {sample.name: sample for sample in sample_messages(context)}
+    worst = samples["wifi-report-worst-case"]
+    grids = re.findall(r"^  2026-\d\d-\d\d  ([DNC?.-]{24})  lost", worst.message.body, re.MULTILINE)
+    assert len(grids) == 8 * 7
+    assert set("".join(grids)) == set("DNC?.-")
+    # A dropout in each of the 24 hours of one day, of which the text tells eight.
+    left_out = re.findall(r"^    \+([0-9]+) more events$", worst.message.body, re.MULTILINE)
+    assert max(int(more) for more in left_out) >= 16
+    page = html_renderer(host="pi")(worst.document)
+    assert len(page.encode()) <= PAGE_BYTES
+    usual = samples["wifi-report"].message
+    assert "Wi-Fi 2026-" in usual.subject
+    assert "ap-hall" in usual.body
+    both = samples["wifi-report-with-alerts"]
+    assert both.message.urgent
+    assert both.message.body.startswith(samples["alerts"].message.body)
+    assert len(html_renderer(host="pi")(both.document).encode()) <= PAGE_BYTES
+
+
 def test_every_sample_shows_every_account_by_the_configured_ending_latch_line_included() -> None:
     # Six characters configured: the samples show each account by six, in the group labels, the
     # repair reports and the latch line the judging pass words alike.
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_cli_mail_preview.py`

Expected (measured with the tests alone on the task before):

```text
FAILED tests/test_cli_mail_preview.py::test_out_writes_one_page_per_kind_and_the_worst_case
FAILED tests/test_cli_mail_preview.py::test_the_wifi_pages_hold_every_hour_state_the_event_cap_and_a_report_under_alerts
FAILED tests/test_cli_mail_preview.py::test_the_worst_case_holds_eight_speakers_every_alerting_kind_and_the_long_names
3 failed, 14 passed
```

- [ ] **Step 3: Write the code**

Patch `src/soundtouch_watchdog/application/mail_preview.py`:

```diff
diff --git a/src/soundtouch_watchdog/application/mail_preview.py b/src/soundtouch_watchdog/application/mail_preview.py
index 96c8ee6..933f809 100644
--- a/src/soundtouch_watchdog/application/mail_preview.py
+++ b/src/soundtouch_watchdog/application/mail_preview.py
@@ -7,9 +7,10 @@ exactly as ``serve`` and ``test-alert`` compose theirs (:func:`~..domain.digest.
 speakers, faults and times are made up. The worst case is every one of them at once on a fully
 broken site: eight speakers, two of them with long names, every fault kind that alerts, recoveries,
 clock repairs (a dry run among them), preset repairs (one held, one spread and latched), the
-watchdog's own notes, the first-pass summary and the note
-of what the floor held back. The site-wide unreachable alert (``unreachable_scope = "site"``) has a
-page of its own, since a site keeps it instead of one per speaker. Every sample
+watchdog's own notes, the first-pass summary, the note
+of what the floor held back and a Wi-Fi report. The site-wide unreachable alert (``unreachable_scope = "site"``) has a
+page of its own, since a site keeps it instead of one per speaker. The Wi-Fi report has three: a
+usual week, the worst week eight speakers can have, and one riding on alerts. Every sample
 carries a document, so every one becomes a page; one that does not is an error, never a page
 quietly left out. Nothing is read from or written to the state, and nothing is sent here.
 """
@@ -50,6 +51,8 @@ from ..domain.self_report import (
 from ..domain.watch import AlertKey, Baseline, KeyState
 from ..domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult
 from ..domain.wedge_report import WedgeReport, owed_wedge_reports, with_wedge_reports
+from ..domain.wifi_report_message import with_wifi_report
+from .wifi_preview import usual_report, worst_report
 
 if TYPE_CHECKING:
     from datetime import tzinfo
@@ -58,6 +61,7 @@ if TYPE_CHECKING:
     from ..domain.clock_report import ClockReport
     from ..domain.digest import Message
     from ..domain.mail_document import Document
+    from ..domain.wifi_report import WifiReport
 
 __all__ = ["PreviewContext", "Sample", "SampleWithoutDocumentError", "sample_messages", "worst_case"]
 
@@ -166,8 +170,9 @@ def sample_messages(context: PreviewContext) -> tuple[Sample, ...]:
     """
     site, now, tz = context.site, context.now, context.tz
     corrupt = CorruptReport(moved_to="/var/lib/soundtouch-watchdog/state.json.corrupt", found_at=now)
+    alerts = compose_digest(_folded(now, kinds=(FindingKind.SHORT, FindingKind.UNREACHABLE)), _context(context))
     messages = {
-        "alerts": compose_digest(_folded(now, kinds=(FindingKind.SHORT, FindingKind.UNREACHABLE)), _context(context)),
+        "alerts": alerts,
         "recoveries": compose_digest(_folded(now, kinds=(), recovered=True, site_recovered=True), _context(context)),
         "first-pass-summary": compose_digest(
             _folded(now, kinds=()), _context(context), first_pass=_first_pass(now, taken=5)
@@ -189,11 +194,24 @@ def sample_messages(context: PreviewContext) -> tuple[Sample, ...]:
         "site-unreachable": compose_digest(_site_unreachable(now), _context(context)),
         "held-back": with_held_note(None, _held_floor(now, site=site), site=site, interval_s=_FLOOR_INTERVAL_S, tz=tz),
         "test-alert": compose_test_alert(site=site, host=context.host, notifier="email", at=now, tz=tz),
+        "wifi-report": with_wifi_report(None, _usual_wifi(context)),
+        "wifi-report-worst-case": with_wifi_report(None, _worst_wifi(context)),
+        "wifi-report-with-alerts": with_wifi_report(alerts, _usual_wifi(context)),
         "worst-case": worst_case(context),
     }
     return tuple(_sample(name, message) for name, message in messages.items())
 
 
+def _usual_wifi(context: PreviewContext) -> WifiReport:
+    speakers = [(device_id, name) for device_id, name, _ in _SPEAKERS[:3]]
+    return usual_report(speakers, site=context.site, now=context.now, tz=context.tz)
+
+
+def _worst_wifi(context: PreviewContext) -> WifiReport:
+    speakers = [(device_id, name) for device_id, name, _ in _SPEAKERS]
+    return worst_report(speakers, site=context.site, now=context.now, tz=context.tz)
+
+
 def _sample(name: str, message: Message | None) -> Sample:
     # Every sample is composed to say something; a None here would silently drop its page.
     if message is None:
@@ -211,8 +229,8 @@ def worst_case(context: PreviewContext) -> Message:
         The message: the hourly floor's note of two held-back messages, every alerting fault kind
         across eight speakers and the site, recoveries, the version-change remark, the accept hint,
         the first-pass summary, the watchdog's notes, three clock repair reports (held, refused,
-        a dry run), two preset repair reports (held, spread) and two POWER press reports (held,
-        woke into the zone).
+        a dry run), two preset repair reports (held, spread), two POWER press reports (held,
+        woke into the zone) and a Wi-Fi report of eight troubled speakers.
     """
     now, tz = context.now, context.tz
     alerting = tuple(kind for kind in FindingKind if kind.alerts)
@@ -225,6 +243,7 @@ def worst_case(context: PreviewContext) -> Message:
     repaired = with_clock_reports(noted, (*_repairs(now), *_dry_run_repairs(now)), site=context.site, tz=tz)
     repaired = with_account_reports(repaired, _preset_repairs(context), site=context.site, tz=tz)
     repaired = with_wedge_reports(repaired, _power_presses(now), site=context.site, tz=tz)
+    repaired = with_wifi_report(repaired, _worst_wifi(context))
     message = with_held_note(
         repaired, _held_floor(now, site=context.site), site=context.site, interval_s=_FLOOR_INTERVAL_S, tz=tz
     )
```

Create `src/soundtouch_watchdog/application/wifi_preview.py`:

```python
"""``mail-preview``'s Wi-Fi reports: made-up readings, folded and composed by the report's own code.

Two reports: the usual one, a week in which three speakers each show another kind of trouble, and
the worst case, eight speakers with every state an hour can have, long names and one day of more
events than a report tells.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from ..domain.wifi import HOUR_S, SshOutcome
from ..domain.wifi_fold import FoldRules, fold_speaker, ranked
from ..domain.wifi_report import Link, Reading, SignalLimits, WifiReport, day_windows
from ..domain.wifi_report_window import yesterday

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from datetime import tzinfo

__all__ = ["usual_report", "worst_report"]

_DAYS: Final = 7
_DAY_HOURS: Final = 24
_MORNING: Final = range(8, 12)
_EVENING: Final = range(20, 21)
#: Coarser than a site's: a preview shows the same page from fewer readings.
_INTERVAL_S: Final = 120
_HALL_5: Final = Link("00:00:5e:00:53:1c", 5300)
_HALL_2: Final = Link("00:00:5e:00:53:1e", 2437)
_ATTIC_5: Final = Link("00:00:5e:00:53:6c", 5500)
#: The last radio has no name, so the page shows how that reads.
_NAMES: Final = {_HALL_5.bssid: "ap-hall", _HALL_2.bssid: "ap-hall"}
_LOGIN_ERROR: Final = "ssh: connect to host 192.0.2.5 port 22: Connection refused"


@dataclass(frozen=True, slots=True)
class _Hour:
    """One hour of one speaker of a preview: which one it is, and its seconds from the window's start."""

    speaker: int
    index: int

    @property
    def clock(self) -> int:
        """The hour of the day, counted from the window's first midnight."""
        return self.index % _DAY_HOURS

    @property
    def last_day(self) -> bool:
        """Whether it lies in the day the report is for."""
        return self.index >= (_DAYS - 1) * _DAY_HOURS


def usual_report(speakers: Sequence[tuple[str, str]], *, site: str, now: int, tz: tzinfo | None) -> WifiReport:
    """A week of a few speakers: one fair with a dropout, one that changes access point, one well.

    Args:
        speakers: Each speaker's device id and name.
        site: The site's name.
        now: Epoch seconds; the report is for the day before.
        tz: The zone the days are cut in.
    """
    return _report(speakers, _usual, site=site, now=now, tz=tz)


def worst_report(speakers: Sequence[tuple[str, str]], *, site: str, now: int, tz: tzinfo | None) -> WifiReport:
    """A week in which every speaker has every kind of trouble; see :func:`usual_report` for the arguments."""
    return _report(speakers, _worst, site=site, now=now, tz=tz)


def _report(
    speakers: Sequence[tuple[str, str]],
    trouble: Callable[[_Hour, int, Reading], Reading | None],
    *,
    site: str,
    now: int,
    tz: tzinfo | None,
) -> WifiReport:
    windows = day_windows(yesterday(now, tz=tz), days=_DAYS, tz=tz)
    rules = FoldRules(windows=windows, interval_s=_INTERVAL_S, tz=tz)

    def readings(speaker: int, name: str) -> Iterator[Reading]:
        for ts in range(windows[0].start, windows[-1].end, _INTERVAL_S):
            passed = ts - windows[0].start
            seen = trouble(_Hour(speaker, passed // HOUR_S), passed % HOUR_S // 60, _well(ts, speaker, name))
            if seen is not None:
                yield seen

    folded = [
        fold_speaker(device_id, readings(speaker, name), rules=rules)
        for speaker, (device_id, name) in enumerate(speakers)
    ]
    return WifiReport(
        site=site,
        interval_s=_INTERVAL_S,
        limits=SignalLimits(),
        windows=windows,
        speakers=ranked([speaker for speaker in folded if speaker is not None]),
        access_points=_NAMES,
    )


def _well(ts: int, speaker: int, name: str) -> Reading:
    # Signals that wander over the day the way a room's do, another way for each speaker.
    hour = ts // HOUR_S
    return Reading(
        ts=ts,
        name=name,
        ip=f"192.0.2.{speaker + 1}",
        reachable=True,
        outcome=SshOutcome.OK,
        link=(_HALL_5, _HALL_2)[speaker % 2],
        signal_dbm=-58 - 4 * (speaker % 4) - (hour * (speaker + 3)) % 7,
        tx_failed=hour,
        error=None,
    )


def _usual(hour: _Hour, minute: int, well: Reading) -> Reading | None:
    first, second = hour.speaker % 3 == 0, hour.speaker % 3 == 1
    if first and hour.last_day and hour.clock in _EVENING and minute in range(12):
        return _lost(well)
    if second and hour.clock in _MORNING and hour.index // _DAY_HOURS % 2 == 0:
        return replace(well, link=_ATTIC_5)
    return well


def _worst(hour: _Hour, minute: int, well: Reading) -> Reading | None:
    moved = replace(well, link=(_HALL_5, _HALL_2, _ATTIC_5)[(hour.index // 3 + hour.speaker) % 3])
    if hour.speaker == 0 and hour.last_day and minute in range(4):
        # A dropout in every hour of the day: more events than a report tells.
        return _lost(well)
    match (hour.index * 5 + hour.speaker) % 11:
        case 0 | 1:
            return _lost(well) if minute in range(25) else moved
        case 2:
            return replace(moved, reachable=False) if minute in range(10) else moved
        case 3:
            return replace(_lost(well), outcome=SshOutcome.REFUSED, error=_LOGIN_ERROR)
        case 4:
            return None
        case _:
            return moved


def _lost(well: Reading) -> Reading:
    return replace(well, reachable=False, outcome=SshOutcome.LOST, link=None, signal_dbm=None, tx_failed=None)
```

Patch `src/soundtouch_watchdog/adapters/cli/commands/mail_preview.py`:

```diff
diff --git a/src/soundtouch_watchdog/adapters/cli/commands/mail_preview.py b/src/soundtouch_watchdog/adapters/cli/commands/mail_preview.py
index b75ee4a..393cbbd 100644
--- a/src/soundtouch_watchdog/adapters/cli/commands/mail_preview.py
+++ b/src/soundtouch_watchdog/adapters/cli/commands/mail_preview.py
@@ -60,8 +60,9 @@ def cli_mail_preview(ctx: click.Context, out: Path | None, send: bool, as_json:
     The samples are composed by the same code serve uses, from made-up speakers and faults: alerts,
     recoveries, the first-pass summary, the start, failing-passes and passes-complete-again notes, a
     corrupt state file, clock repairs, a dry-run repair, the site-wide unreachable alert, the note of
-    messages the hourly limit held back, the test message, and a worst case holding all of them but
-    the site-wide alert on eight speakers. With --out each becomes <name>.html in that directory
+    messages the hourly limit held back, the test message, the Wi-Fi report (a usual week, the worst
+    one, and riding on alerts), and a worst case holding all of them but the site-wide alert on eight
+    speakers. With --out each becomes <name>.html in that directory
     (created if missing), to open in a browser. With --send the worst case goes to the configured
     email recipients instead, to open in a real mail app; its subject starts with "[PREVIEW] ".
     Nothing is read from or written to the state file.
```

- [ ] **Step 4: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_cli_mail_preview.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `17 passed`, and no finding from any of the four checks.

- [ ] **Step 5: Prove the tests can fail**

Save as `$SCR/t11.json`:

```json
{
 "tests": [
  "tests/test_cli_mail_preview.py"
 ],
 "arms": [
  {
   "label": "no hour without a sample",
   "file": "src/soundtouch_watchdog/application/wifi_preview.py",
   "old": "        case 4:\n            return None\n",
   "new": ""
  },
  {
   "label": "no hour without a login",
   "file": "src/soundtouch_watchdog/application/wifi_preview.py",
   "old": "outcome=SshOutcome.REFUSED",
   "new": "outcome=SshOutcome.LOST"
  },
  {
   "label": "no day past the event cap",
   "file": "src/soundtouch_watchdog/application/wifi_preview.py",
   "old": "if hour.speaker == 0 and hour.last_day and minute in range(4):",
   "new": "if False:"
  },
  {
   "label": "the alerts page without alerts",
   "file": "src/soundtouch_watchdog/application/mail_preview.py",
   "old": "with_wifi_report(alerts, _usual_wifi(context))",
   "new": "with_wifi_report(None, _usual_wifi(context))"
  },
  {
   "label": "no name shown",
   "file": "src/soundtouch_watchdog/application/wifi_preview.py",
   "old": "access_points=_NAMES,",
   "new": "access_points={},"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t11.json" --python .venv/bin/python --timeout 120`

Expected: 5 of 5 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 6: Commit**

Write `feat(cli): show the Wi-Fi report in mail-preview` as the one line of `$SCR/t11-msg.txt` first, then run:

```bash
git -C "$WT" add -- src/soundtouch_watchdog/application/mail_preview.py \
    src/soundtouch_watchdog/application/wifi_preview.py \
    src/soundtouch_watchdog/adapters/cli/commands/mail_preview.py \
    tests/test_cli_mail_preview.py
git -C "$WT" commit -F "$SCR/t11-msg.txt"
```

### Task 12: The report's memory does not grow with the samples

A test only. SQLite's memory is not Python's, so a child process builds the report and reads its own peak.

**Files:**
- Test: `tests/test_wifi_report_memory.py` (new)
- Test: `tests/wifi_report_child.py` (new)

**Skills:** none

**Interfaces:**
- Consumes: `build_report`, `WatchdogDb.write_round`
- Produces:
  - `tests/wifi_report_child.py`, which also prints the seconds the build took

**Out of scope** - do NOT touch, though they look related:
- `src/` - a failure here is a defect of Task 2, 3 or 9, reported and not hidden by a larger margin.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- the difference is over 8 MiB.

- [ ] **Step 1: Write the tests**

Create `tests/test_wifi_report_memory.py`:

```python
"""The report is built in memory that does not grow with the samples it reads.

A child process builds it over a real database, and its own peak is read: SQLite's memory is not
Python's, so tracing Python's allocations would miss it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import soundtouch_watchdog
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.domain.wifi import Sample, SshOutcome

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.os_linux

_DAY_S = 86_400
_DAYS = 14
_SPEAKERS = 8
_LAST_DAY = "2026-12-04"
_END = int(datetime(2026, 12, 5, tzinfo=UTC).timestamp())
#: What thirteen more days may add: their rows and hours, never their 150,000 samples.
_MARGIN_KIB = 8 * 1024


def _samples(day_start: int) -> Iterator[Sample]:
    for ts in range(day_start, day_start + _DAY_S, 60):
        for speaker in range(_SPEAKERS):
            lost = (ts // 60 + speaker) % 97 == 0
            yield Sample(
                device_id=f"F0F00000000{speaker}",
                ts=ts,
                name=f"Speaker {speaker}",
                ip=f"192.0.2.{speaker + 1}",
                reachable=not lost,
                ssh_outcome=SshOutcome.LOST if lost else SshOutcome.OK,
                connected=None if lost else True,
                bssid=None if lost else f"00:00:5e:00:53:{(ts // 7200 + speaker) % 3:02x}",
                ssid=None if lost else "Example-SSID",
                freq_mhz=None if lost else 5300,
                signal_dbm=None if lost else -60 - ts // 60 % 15,
                signal_avg_dbm=None,
                tx_bitrate_mbit=None,
                rx_bitrate_mbit=None,
                tx_retries=None,
                tx_failed=None if lost else ts // 600,
                tx_packets=None,
                rx_packets=None,
                inactive_ms=None,
                error="timed out" if lost else None,
                took_ms=700,
            )


def _built(database: Path, *, days: int) -> tuple[int, int]:
    """The child's peak in KiB and the samples of its first speaker."""
    ran = subprocess.run(
        [sys.executable, "-m", "wifi_report_child"],
        cwd=Path(__file__).parent,
        env={**os.environ, "PYTHONPATH": str(Path(soundtouch_watchdog.__file__).parent.parent)},
        input=f"{database}\n{_LAST_DAY}\n{days}\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    peak, _took, samples = ran.stdout.split()
    return int(peak), int(samples)


def test_two_weeks_of_eight_speakers_take_no_more_memory_than_a_day(tmp_path: Path) -> None:
    database = tmp_path / DB_FILE_NAME
    with WatchdogDb.open(database) as store:
        for day in range(_DAYS):
            store.write_round(list(_samples(_END - (day + 1) * _DAY_S)))
    one_day, one_day_samples = _built(database, days=1)
    two_weeks, two_weeks_samples = _built(database, days=_DAYS)
    assert (one_day_samples, two_weeks_samples) == (1440, _DAYS * 1440)
    assert two_weeks - one_day < _MARGIN_KIB
```

Create `tests/wifi_report_child.py`:

```python
"""Build and render the Wi-Fi report of a stored database, then print what that took: run as a program.

``python -m wifi_report_child`` reads the database's path, the last day and the number of days from
standard input, a line each. It prints the process's peak memory in KiB, the seconds the build took,
and the samples of the first speaker, so a caller knows it read them.
"""

from __future__ import annotations

import re
import sys
import time
from datetime import UTC, date
from datetime import time as clock_time
from pathlib import Path

from soundtouch_watchdog.adapters.notifiers.email import html_renderer
from soundtouch_watchdog.adapters.store.sqlite import WatchdogDb
from soundtouch_watchdog.application.wifi_report import WifiReportConfig, WifiReportPorts, build_report
from soundtouch_watchdog.domain.wifi_report import SignalLimits, day_windows
from soundtouch_watchdog.domain.wifi_report_due import ReportTime
from soundtouch_watchdog.domain.wifi_report_message import with_wifi_report


def main(database: str, last: str, days: str) -> None:
    """Build, compose and render, then print the three figures."""
    config = WifiReportConfig(
        site="home", due=ReportTime(clock_time(7), UTC), days=int(days), interval_s=60, limits=SignalLimits()
    )
    ports = WifiReportPorts(open_samples=lambda: WatchdogDb.open(Path(database), read_only=True), names=None)
    started = time.perf_counter()
    report = build_report(config, ports, windows=day_windows(date.fromisoformat(last), days=int(days), tz=UTC))
    took = time.perf_counter() - started
    message = with_wifi_report(None, report)
    assert message.document is not None
    html_renderer(host="pi")(message.document)
    # The peak of this program alone: exec started it at zero.
    peak = re.search(r"^VmHWM:\s+([0-9]+) kB", Path("/proc/self/status").read_text(encoding="utf-8"), re.MULTILINE)
    assert peak is not None
    print(peak.group(1), f"{took:.2f}", sum(day.samples for day in report.speakers[0].days))


if __name__ == "__main__":
    main(*sys.stdin.read().splitlines())
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q tests/test_wifi_report_memory.py`

This task adds no code, so its test passes at once. What shows that it can fail is its battery (Step 4): both arms hold the samples and go red.

Expected (measured with the tests alone on the task before):

```text
1 passed
```

- [ ] **Step 3: Prove the tests can fail**

Save as `$SCR/t12.json`:

```json
{
 "tests": [
  "tests/test_wifi_report_memory.py"
 ],
 "arms": [
  {
   "label": "the samples of a speaker held at once",
   "file": "src/soundtouch_watchdog/application/wifi_report.py",
   "old": "limit.over(reader.readings(device_id, since=since, until=until))",
   "new": "list(limit.over(reader.readings(device_id, since=since, until=until)))"
  },
  {
   "label": "the rows of a speaker held at once",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "(_READINGS, (device_id, since, until)):",
   "new": "(_READINGS, (device_id, since, until)).fetchall():"
  }
 ]
}
```

Run: `python3 "$MA" --battery "$SCR/t12.json" --python .venv/bin/python --timeout 120`

Expected: 2 of 2 arms `KILLED`, exit code 0, `git status --short` as before.

- [ ] **Step 4: Commit**

Write `test(wifi): the report is built in memory that does not grow with the samples` as the one line of `$SCR/t12-msg.txt` first, then run:

```bash
git -C "$WT" add -- tests/test_wifi_report_memory.py \
    tests/wifi_report_child.py
git -C "$WT" commit -F "$SCR/t12-msg.txt"
```

### Task 13: Documentation and changelog

What a person who runs the watchdog has to know, in the places they look.

**Files:**
- Modify: `CHANGELOG.md`
- Modify: `CONFIG.md`
- Modify: `README.md`
- Modify: `docs/systemdesign/module_reference.md`
- Modify: `skills/soundtouch-watchdog/SKILL.md`

**Skills:** bitranox:write-humanize-en, bitranox:docs-write-architecture

**Interfaces:**
- Consumes: the finished behaviour
- Produces:
  - nothing for later tasks

**Out of scope** - do NOT touch, though they look related:
- `docs/plans/` - the design keeps its text; this plan names where it did not hold.

**STOP conditions** - stop and report rather than improvise, if:
- a patch does not apply, or the code around it is not what the patch shows;
- a step's check fails twice after one reasonable fix;
- a file not listed above has to change;
- a sentence does not match what the program prints when you run it.

- [ ] **Step 1: See what is missing**

Run: `.venv/bin/python -m pytest -q tests/test_repair_docs.py tests/test_documented_config_examples.py tests/test_readme_exit_codes.py`

No test is new. `test_the_readme_commands_table_lists_every_command_the_help_lists` fails since Task 10 added `wifi`; it is the RED of this task.

Expected (measured with the tests alone on the task before):

```text
FAILED tests/test_repair_docs.py::test_the_readme_commands_table_lists_every_command_the_help_lists
1 failed, 239 passed
```

- [ ] **Step 2: Write the text**

Patch `CHANGELOG.md`:

```diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index 01c262d..f19d9f5 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -6,6 +6,26 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
 
 ## [Unreleased]
 
+### Added
+- A daily Wi-Fi report while `[watchdog.wifi] enabled` is on: from `report_at` (07:00 in
+  `[watchdog.alerts] timezone`) each speaker's signal, dropouts, channels and access points of the last
+  `report_days` (7) complete days, as charts in the HTML mail and as letters and a table in the plain
+  text. `[watchdog.messages.<notifier>] wifi_report` switches it, on for email and off for ntfy. It
+  starts the hourly message limit like any message. While sampling is off nothing is built or sent.
+- Access points in the report have the name the network gives their address, or the one you set in
+  `[watchdog.wifi.access_points]`, which wins. `access_point_dns = false` switches the look-up off.
+- `soundtouch-watchdog wifi report [--days N | --since DATE] [--json]` prints the report of any stored
+  days.
+- `mail-preview` shows the Wi-Fi report: a usual week, the worst one, and one below alerts.
+
+### Changed
+- With Wi-Fi sampling on, a configuration that loaded before is refused (exit 78) in two cases:
+  `retention_days` of 7 or less while `report_days` is not set below it, and passes so close together
+  that the 30 seconds a report may take no longer fit between them. The refusal names the keys.
+- Once a day of the report is settled, the state file has a key (`wifi_reported_day`) 0.4.6 does not
+  know: a rollback then sets the file aside and starts with an empty state, so every last-known-good,
+  repair window and latch is forgotten. Without sampling the key is never written.
+
 ## [0.4.6] - 2026-12-24
 
 ### Changed
```

Patch `CONFIG.md`:

````diff
diff --git a/CONFIG.md b/CONFIG.md
index 634282b..97c12cb 100644
--- a/CONFIG.md
+++ b/CONFIG.md
@@ -735,8 +735,8 @@ direct SMTP egress even while ntfy and the heartbeat go dark.
 ## Messages: which notifier is sent what
 
 Each configured notifier has its own table of switches, `[watchdog.messages.email]` and
-`[watchdog.messages.ntfy]`. Every switch defaults to `true`, so with no change each notifier is
-sent exactly what it was before. A switch turned off leaves that part out of that notifier's
+`[watchdog.messages.ntfy]`. Every switch defaults to `true` except `wifi_report` for ntfy, whose
+text is far longer than a push message. A switch turned off leaves that part out of that notifier's
 message only; the other notifier still gets it. A table for a notifier that is not configured has
 no effect. The shipped file is `64-watchdog-messages.toml`.
 
@@ -750,6 +750,7 @@ no effect. The shipped file is `64-watchdog-messages.toml`.
 | `failing_passes`        | boolean | Several passes in a row failed (the watchdog itself is in trouble)                                                                                                                                  |
 | `passes_complete_again` | boolean | Passes complete again after that report                                                                                                                                                             |
 | `repairs`               | boolean | Every clock repair result, dry runs included (see "Repair: the speaker clock")                                                                                                                      |
+| `wifi_report`           | boolean | The daily Wi-Fi report, while `[watchdog.wifi] enabled` is on (see "Wi-Fi sampling"); `false` for ntfy                                                                                              |
 | `muted_kinds`           | list    | Alert kinds this notifier never sends, nor their recoveries (`"unreachable"`)                                                                                                                       |
 
 How serve routes by these switches:
@@ -765,6 +766,8 @@ How serve routes by these switches:
   log line counts the recoveries settled that way; a corrupt notice no notifier carries (the state
   file's or the Wi-Fi sample database's) is logged as a warning naming where the corrupt file was moved. An alert kind that no notifier carries is still
   found and logged, but never held, alerted or recovered.
+- The daily Wi-Fi report stays owed until a notifier whose `wifi_report` is on took it. With
+  `wifi_report` off everywhere it is neither built nor owed.
 - The start message goes to each notifier whose `start` is on, and the corrupt-state notice to each
   whose `corrupt_state` is on, alone when `start` is off. While Wi-Fi sampling is on, `serve`'s
   start checks the sample database (`watchdog.sqlite` in the state directory) first and moves a
@@ -788,7 +791,8 @@ How serve routes by these switches:
 - A notifier with every switch off is not watched for health: it is never sent anything, so its
   failing streak could never end. Its `repairs` switch counts only while `[watchdog.repair]` is
   enabled with `clock-reset` in its kinds (a dry run too): with the clock repair off, a notifier
-  with every other switch off counts as one with every switch off. Its streak is dropped at the
+  with every other switch off counts as one with every switch off. Its `wifi_report` switch counts
+  only while `[watchdog.wifi] enabled` is on, in the same way. Its streak is dropped at the
   next start or pass, and no `notifier-failing` alert or `self-check` problem is raised for it.
   Turn a switch back on and it starts fresh: if it still fails, it alerts again after 3 failed
   deliveries in a row (`notifier_failing = 3`). An earlier `notifier-failing` alert for it is
@@ -1415,15 +1419,22 @@ the passes run on. A sampler thread that ends any other way is logged as an erro
 at the next site pass. While `enabled` is false, nothing samples and `watchdog.sqlite` is neither
 created nor read.
 
-| Key                 | Type            | Default | What it sets                                                               |
-|---------------------|-----------------|---------|----------------------------------------------------------------------------|
-| `enabled`           | boolean         | `false` | Sample the Wi-Fi speakers                                                  |
-| `exclude`           | list of strings | `[]`    | Speakers never sampled, each by its name or its device id                  |
-| `sample_interval_s` | integer         | `60`    | Seconds between two samples of a speaker, on the wall-clock grid: 30..3600 |
-| `tcp_timeout_s`     | number          | `3.0`   | Seconds port 8090 has to accept the connect: above 0, at most 30           |
-| `ssh_timeout_s`     | integer         | `30`    | Seconds one ssh call to the speaker may take, whole: 5..120                |
-| `max_parallel`      | integer         | `8`     | Speakers probed at once, 1..64; each next one as a probe ends              |
-| `retention_days`    | integer         | `14`    | Days of samples kept: 1..365                                               |
+| Key                 | Type            | Default   | What it sets                                                               |
+|---------------------|-----------------|-----------|----------------------------------------------------------------------------|
+| `enabled`           | boolean         | `false`   | Sample the Wi-Fi speakers                                                  |
+| `exclude`           | list of strings | `[]`      | Speakers never sampled, each by its name or its device id                  |
+| `sample_interval_s` | integer         | `60`      | Seconds between two samples of a speaker, on the wall-clock grid: 30..3600 |
+| `tcp_timeout_s`     | number          | `3.0`     | Seconds port 8090 has to accept the connect: above 0, at most 30           |
+| `ssh_timeout_s`     | integer         | `30`      | Seconds one ssh call to the speaker may take, whole: 5..120                |
+| `max_parallel`      | integer         | `8`       | Speakers probed at once, 1..64; each next one as a probe ends              |
+| `retention_days`    | integer         | `14`      | Days of samples kept: 1..365                                               |
+| `report_at`         | string          | `"07:00"` | Local time the daily report is owed from, `"HH:MM"`                        |
+| `report_days`       | integer         | `7`       | Complete days the report covers: 1..14, below `retention_days`             |
+| `good_dbm`          | integer         | `-65`     | The weakest signal that is still good, in dBm                              |
+| `fair_dbm`          | integer         | `-70`     | The weakest that is still fair, below `good_dbm`                           |
+| `weak_dbm`          | integer         | `-76`     | The weakest that is weak; anything below is very weak                      |
+| `access_point_dns`  | boolean         | `true`    | Look up access points' names in the name service                           |
+| `access_points`     | table           | `{}`      | Names given by hand, by radio address (BSSID); they win                    |
 
 Which speakers are Wi-Fi speakers, the pass finds out: while `enabled` is true, every site pass
 (and every station pass, which takes a site pass's place) asks each speaker it reads for
@@ -1466,6 +1477,13 @@ shipped file hid. Besides each key's range, these are refused (exit 78):
 - While `enabled` is true, `tcp_timeout_s` plus `ssh_timeout_s` above
   `[watchdog.intervals] pass_deadline_s`: a stop of `serve` waits for the probes already running,
   and the stop timeout `install-service` gives the unit is never shorter than the pass deadline.
+- While `enabled` is true, `report_days` not below `retention_days`: samples are deleted by age, so
+  by the time of the report the first of `retention_days` days has lost its first hours.
+- `good_dbm`, `fair_dbm` and `weak_dbm` not each below the one before it.
+- An `access_points` key that is no radio address, the same address twice in another spelling, or a
+  name that is blank, longer than 32 characters or holds an invisible character.
+- While `enabled` is true, passes too close together for the time a report may take: `serve` adds 30
+  seconds to the time a pass may spend on delivering messages.
 - An `exclude` entry that is blank, or that holds a control character or an invisible formatting
   character; the refusal names the entry's position, not its text.
 
@@ -1484,6 +1502,50 @@ enabled = true
 exclude = ["Speaker 2"]
 ```
 
+### The daily Wi-Fi report
+
+While `enabled` is true, a report of the last `report_days` complete days goes out once a day, with
+the first message after `report_at` that the hourly limit lets through. `report_at` is read in
+`[watchdog.alerts] timezone`, else in the host's own zone; a container without `TZ` runs in UTC, so
+name the zone there. The HTML mail draws, for each speaker, yesterday hour by hour, the whole window
+as a grid, the channels and access points it was on, and what happened; the plain text has the same
+as letters and a table. The speaker with the most minutes without Wi-Fi yesterday comes first.
+
+- It comes even when all is well, and says in its subject when yesterday has no samples.
+- Switching sampling on sends no report about the past: the first one comes at the next `report_at`.
+  After days without `serve`, one report comes, for yesterday.
+- Like every message it starts the hourly limit: an alert that falls due within the hour after it
+  waits for the rest of that hour. Choose `report_at` accordingly.
+- Large mail services cut a long mail off, so the page stays below 80,000 bytes: with many speakers
+  in much trouble, those with the least keep a short card without charts. Their figures are in the
+  plain text and in `wifi report`.
+- A report whose samples cannot be read (a locked or damaged database) is tried again with every
+  pass; one warning a day says why.
+
+**Names of access points.** A speaker reports the radio address (BSSID) of its access point, not its
+name. The report shows the name from `[watchdog.wifi.access_points]` when there is one. Else, with
+`access_point_dns` on, it looks for the access point among this host's network neighbours: many
+access points give their radios addresses that differ from their own network address only in the
+last digits, by 2 at most. That is a rule of thumb taken from one maker's devices. When exactly one
+neighbour is nearest, the name service is asked for the name of its address. To find a neighbour
+the host has not talked to lately, one empty datagram goes to each address of the speakers' network
+(at most 254, in the host's own subnet), at most once per report. All of it takes 5 seconds at most.
+When it finds no name, the report shows the last two digits, such as `..1f`: look the full address
+up with `wifi report --json` and name it by hand:
+
+```toml
+# In a TOML file; one access point has one radio address per band
+[watchdog.wifi.access_points]
+"00:00:5e:00:53:1c" = "hall"
+"00:00:5e:00:53:1e" = "hall"
+```
+
+`soundtouch-watchdog wifi report` prints the plain text at any time, run as the user `serve` runs
+as: the last `report_days` days, `--days N` days, or everything from `--since 2026-12-01` or
+`--since 2026-12-01T14:00` on, always up to today's midnight. `--json` prints every hour and the
+first events of each day. It exits 0 when there are samples in these days, 1 when there are none, 2
+when it could not tell (no database yet, or one it cannot read), 78 for a configuration to fix.
+
 ---
 
 ## Customization Best Practices
````

Patch `README.md`:

```diff
diff --git a/README.md b/README.md
index 720dc93..0705d9b 100644
--- a/README.md
+++ b/README.md
@@ -69,6 +69,9 @@ CONFIG.md, "Repair: a wedged speaker (POWER)". Every repair starts as a dry run.
 - When an alert falls due, the watchdog waits five minutes and reads again; if the fault is gone,
   no alert goes out.
 - An open fault is repeated at most every six hours, and you get a recovery message when it clears.
+- With Wi-Fi sampling on (off by default), a daily report shows each speaker's signal, dropouts,
+  channels and access points over the last week, as charts in the mail. See CONFIG.md, "Wi-Fi
+  sampling".
 - It watches itself: a start message when the service starts (saying how long it was down), an
   optional heartbeat ping to a dead-man service such as healthchecks.io, and the `notifier-failing`
   finding when its own alerts cannot be delivered.
@@ -105,6 +108,7 @@ There are 17 kinds of finding. Two of them are reported but never alert.
 | `serve`                    | the watchdog itself: run until stopped, a pass every 10 minutes, the streams daily, alerts as they fall due                                                                                                                                                            |
 | `accept`                   | after a deliberate change (new presets, a retired speaker): take the current state as the new last-known-good                                                                                                                                                          |
 | `test-alert`               | send one labelled test message through every notifier                                                                                                                                                                                                                  |
+| `wifi`                     | `wifi report`: print the Wi-Fi report of any stored days (`--days N`, `--since DATE`, `--json`)                                                                                                                                                                        |
 | `mail-preview`             | write every kind of mail as an HTML page to look at (`--out DIR`), or mail the worst case to the configured recipients (`--send`)                                                                                                                                      |
 | `self-check`               | check that this user and configuration can run `serve`, and summarise the state: last pass, open alerts, each repair kind's mode, the preset repair's latch                                                                                                            |
 | `repair`                   | repair one speaker's account (presets) now, as a pass would (`--speaker <id or address>`, `--dry-run`)                                                                                                                                                                 |
```

Patch `docs/systemdesign/module_reference.md`:

```diff
diff --git a/docs/systemdesign/module_reference.md b/docs/systemdesign/module_reference.md
index 83ded44..b6e04c9 100644
--- a/docs/systemdesign/module_reference.md
+++ b/docs/systemdesign/module_reference.md
@@ -37,6 +37,8 @@ then application, then domain, which imports no other layer and writes no markup
 | `domain/ahead_note.py`                                                         | How long a repair, a press or a view has held something while the host's clock was wrong         |
 | `domain/{wedge_choice,wedge_repair,wedge_notes,wedge_report}`                  | Choose, judge, note and report the POWER press of a speaker stuck in setup                       |
 | `domain/wifi.py`                                                               | Pure Wi-Fi rules: the probe command, reading `iw` output, one sample, the set of Wi-Fi speakers  |
+| `domain/{wifi_report,wifi_fold,wifi_report_due,wifi_report_window}.py`         | The daily Wi-Fi report: its records, the fold of samples into them, when it is owed, which days  |
+| `domain/{wifi_report_text,wifi_report_message}.py`, `domain/access_point.py`   | The report as text and as a message; which neighbour owns a radio                                |
 | `domain/{errors,enums,text,shell,repair_types,repair_message}`                 | Shared values: typed errors, enums, cleaning of reported text, how a command ended               |
 | `application/{ports,install_ports}.py`                                         | The ports every use case acts through, as `Protocol` classes                                     |
 | `application/{watch_pass,site,check,state}.py`                                 | One pass: read the site, classify, fold and save under the state lock; `check` reads only        |
@@ -44,6 +46,7 @@ then application, then domain, which imports no other layer and writes no markup
 | `application/{account_repair,clock_repair,wedge_repair,repair_budget}.py`      | The repair steps a pass runs under the state lock, each inside its own time budget               |
 | `application/confirm_clock.py`                                                 | How much of each alert's confirm hold is left, in the time that passed, however the clock is set |
 | `application/{accept,repair_command,repair_reset,release_speaker}.py`          | The owner's commands that write the state file, under the same lock and deadline as a pass       |
+| `application/{wifi_report,wifi_preview}.py`                                    | Build the Wi-Fi report from the store and the network; the made-up ones `mail-preview` shows     |
 | `application/{sampler,wifi_set}.py`                                            | The Wi-Fi sampler thread and the set of Wi-Fi speakers each pass records                         |
 | `application/{self_check,install_service,install_refusals,install_verdict}.py` | `self-check`, and `install-service` with its refusals and its verdict on the started unit        |
 | `application/{systemd_unit,unit_status}.py`                                    | Render the unit and its configuration drop-in; read what systemd says about the unit             |
@@ -53,6 +56,7 @@ then application, then domain, which imports no other layer and writes no markup
 | `adapters/stream/`                                                             | Probe a station stream URL: fetch its first bytes, follow a playlist one level                   |
 | `adapters/state/`                                                              | The state file: schema, atomic save, OS lock, and a probe of the rights to write it              |
 | `adapters/store/`                                                              | The SQLite database of Wi-Fi samples and the set of Wi-Fi speakers, with its migrations          |
+| `adapters/access_points.py`                                                    | Name access points from the host's neighbour table and the name service                          |
 | `adapters/notifiers/`                                                          | The email notifier (plain text and HTML) and the ntfy notifier, behind the `Notifier` port       |
 | `adapters/email/`                                                              | SMTP sending through btx_lib_mail and the `[email]` section as its configuration                 |
 | `adapters/heartbeat.py`                                                        | The dead-man ping to a monitoring service, its URL treated as a secret                           |
```

Patch `skills/soundtouch-watchdog/SKILL.md`:

```diff
diff --git a/skills/soundtouch-watchdog/SKILL.md b/skills/soundtouch-watchdog/SKILL.md
index 4bc8b46..0e37062 100644
--- a/skills/soundtouch-watchdog/SKILL.md
+++ b/skills/soundtouch-watchdog/SKILL.md
@@ -27,7 +27,7 @@ example files are in
 ## Three rules that decide the outcome
 
 **Run every command that touches the state as the user `serve` runs as, never as root.**
-That is `accept`, `self-check`, `repair`, `repair-reset` and `release-speaker`. As root (a plain
+That is `accept`, `self-check`, `repair`, `repair-reset`, `release-speaker` and `wifi report`. As root (a plain
 `sudo`) they exit 78 and change nothing, since the state file belongs to the service user. A
 `serve` started by hand through `sudo` does the harm. Nothing refuses it, and it leaves root-owned
 files in the state directory, so the service then exits 78. On the systemd route
@@ -182,6 +182,10 @@ smtp_password = "replace-with-your-smtp-password"
   (CONFIG.md, "Messages"). Each notifier gets at most one message an hour
   (`[watchdog.alerts] min_interval_s`); what the floor holds back is sent later, not lost. The
   start message has an hourly floor of its own, so a restart does not delay an alert.
+- With `[watchdog.wifi] enabled` on, a daily Wi-Fi report goes out by email from `report_at` (07:00
+  local time) on: signal, dropouts, channels and access points per speaker. `wifi report` prints it
+  for any stored days, as the run user. An access point shown as `..1f` has no name the network
+  gives: add it to `[watchdog.wifi.access_points]` (CONFIG.md, "The daily Wi-Fi report").
 
 ## Make the first run a good one
 
```

- [ ] **Step 3: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_repair_docs.py tests/test_documented_config_examples.py tests/test_readme_exit_codes.py && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/lint-imports && .venv/bin/pyright --pythonpath .venv/bin/python`

Expected: `241 passed`, and no finding from any of the four checks.

- [ ] **Step 4: Compare the text with the program**

Run: `.venv/bin/python -m soundtouch_watchdog wifi report --help` and `.venv/bin/python -m soundtouch_watchdog mail-preview --out "$SCR/pages"`.

Expected: the options, defaults and exit codes the help prints are those of CONFIG.md, and `$SCR/pages` holds `wifi-report.html`, `wifi-report-worst-case.html` and `wifi-report-with-alerts.html`.

- [ ] **Step 5: Run the whole gate**

Run: `git -C "$WT" add -A && make test > "$SCR/gate.log" 2>&1; echo "rc=$?"`

Expected: `rc=0`.

- [ ] **Step 6: Commit**

Write `docs: the daily Wi-Fi report, its settings and its command` as the one line of `$SCR/t13-msg.txt` first, then run:

```bash
git -C "$WT" add -- CHANGELOG.md \
    CONFIG.md \
    README.md \
    docs/systemdesign/module_reference.md \
    skills/soundtouch-watchdog/SKILL.md
git -C "$WT" commit -F "$SCR/t13-msg.txt"
```

### Task 14: Prove it on one site

**Files:** none.

**Skills:** none

**Interfaces:**
- Consumes: a release that holds Tasks 1 to 13, installed on one site by the owner's usual route.
- Produces: the answers to what this plan could only assume.

**Out of scope** - do NOT touch, though they look related:
- the other sites - they follow once this one is through.
- the older daily mail some sites still send - its retirement is milestone M5.

**STOP conditions** - stop and report rather than improvise, if:
- the owner has not agreed to the release and to the site;
- `self-check` as the service user is not clean before the start.

Read-only on the site except for the installation. `SITE` is the host, `SVC` the unit's user.

- [ ] **Step 1: The command, as the service user**

Run on the site: `sudo -u "$SVC" soundtouch-watchdog wifi report --days 1 --json > /tmp/wifi-report.json; echo "rc=$?"`

Expected: `rc=0`, and `data.speakers` names every speaker sampled. `rc=78` naming `retention_days`
means the first entry of "Where the design did not hold" applies: set `report_days` lower.

- [ ] **Step 2: The names of the access points**

In that file, `data.access_points` maps radio addresses to names. Compare each with the access
point's own label or its admin page.

Pass: every name shown is right. A radio with no name is a pass too, and is named by hand. A WRONG
name is a failure of the inferred rule (decision 17): switch `access_point_dns` off and report it.

- [ ] **Step 3: The names under the unit's sandbox**

The first report `serve` sends is built inside the sandbox. Pass: its mail shows the same names as
Step 2. If Step 2 has names and the mail shows `..1f`, the sandbox stops the lookup: report it.

- [ ] **Step 4: The report arrives once**

After the next 07:00, read the journal of the unit's running invocation for
`pass: the Wi-Fi report for <yesterday> was delivered`. Pass: that line stands there once, and once
more the next day. `the Wi-Fi report for <day> could not be built and stays owed` is a failure that
says its own reason.

- [ ] **Step 5: The owner looks at the mail**

On the phone, a tablet and a desktop, in light and in dark: the charts are aligned, no text is cut,
and the mail program shows no "message clipped" line. This is the only check of how real mail
programs take omitted end tags and `bgcolor`; before it, the page was seen in Chrome only.

<!-- fmt:on -->

## Questions for the owner

1. **Does the report share the hourly message limit?** Settled on 2026-12-24 as the owner was
   recommended: it has a limit of its own, so an alert after it is sent at once and two mails within
   an hour are possible. See decision 23.

## Build and replay record

Each task was built as one commit in a scratch clone of `8eb6ffe`, with its own environment
(Python 3.15.3). At each commit ran: ruff check, ruff format check, pyright strict, import-linter
and that task's tests. The blocks above were cut from those commits.

| Check                                                         | Result                               |
|---------------------------------------------------------------|--------------------------------------|
| Lint, format, layers and types at each of the 13 commits      | no finding                           |
| Each task's tests at its commit                               | green; the counts stand in the tasks |
| Whole suite without `integration` on the last commit          | 7517 passed, 2 skipped               |
| Mutation arms, Tasks 1 to 12, each on its own commit          | 99 of 99 killed                      |
| Plan text applied to `8eb6ffe`, tree compared after each task | 13 of 13 the same                    |
| The same with one character of one block changed              | reported as different                |

- Two of the 99 arms are killed by an error and not by an assertion. In Task 1 a configuration that
  must load is refused; in Task 10 the JSON envelope is not printed, so the test has nothing to
  read. Both are the fault the arm stands for. `mutation_arm.py` prints `KILLED BY ERROR` for them.
- The first run of the batteries left eight arms alive and one hanging. Four tests were made sharper (a stored day
  given as whole seconds, a due part nobody carried, a default route without a gateway, the count
  of events left out), three arms were wrong, and two needed the doctest that already covers them.
- Not in the batteries: taking the wrapping of a group's commands out of `root.py` changes nothing a
  test can see today, because `wifi report` also refuses a failed start when it loads its settings.
  It stays for the next command of a group, as every plain command has both.
- One test of Task 6 is skipped unless it runs as root: it listens on the discard port to see the
  datagram arrive. The sandbox run above did send them.
- `make test` itself was NOT run on this code; its stages were, one by one. Coverage and the
  dependency audit are first measured in Task 13.
- Not tested: how long `serve` takes to stop while a report is being built. The read checks its limit
  between two rows and the lookup is bounded, so at most the 30 s of decision 2.
