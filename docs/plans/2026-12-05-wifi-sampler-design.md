# Wi-Fi sampler, daily Wi-Fi report and the wifi-link alert - design (backlog rank 31)

The watchdog takes over the per-minute Wi-Fi sampling that a separate script does today in the home
site's service container, keeps the samples in its own SQLite file, mails a daily seven-day report
with a per-speaker timeline, and raises a `wifi-link` finding through the normal alert path. While
`wifi-link` is alerted for a speaker, that speaker's later `unreachable` alert is held back.

The design is built, except the one-time import of the old JSONL (section 7.5), which the owner
dropped on 2026-12-27: the watchdog has no `wifi.import_jsonl` setting. Points the owner decided are
marked **decided** and quoted verbatim below; everything else is a **proposal** and says so.

## 0. The owner's decisions this design is bound by

Verbatim from the git-ignored `EXECUTION-USER-REVIEW.md` (main checkout). Line wraps of that file
are joined here; the words are unchanged, except that host and room names are replaced by
placeholders (site-a, site-b, site-c; Speaker A, B, C). The unredacted words stay in that file.

- **Origin, 2026-10-12 10:25.** Owner request: "we have some reachibility check on site-a (or
  its node?) - also integrate that. make sure that all mails can be enabled/disabled in the tomml
  config files. and make sure that all magic numbers, settings, constats a user might want to change
  are in seperate config files in the config.d directory, with sensible grouping." Chosen: "Both".
- **Q1, 2026-11-08 11:16.** "B. The full [31] in one go. Sampling runs inside `serve` on its own
  cadence, with the watchdog's own storage and retention, and the report goes out as a watchdog
  message with an on/off switch. Upside: one step, and no timers left in the site-a repo
  afterwards."
- **Q2, 2026-11-08 12:05.** User answer "A - sqlite, maybe there are more things in watchdog that
  needs that database ?", chosen option in part: "One `sample` table with today's fields, an index
  on (speaker, time), and retention by deleting rows older than N days (default 14). The existing
  `/var/log/soundtouch-wifi/samples.jsonl*` is imported once on first start." and "The report reads
  with SQL a day at a time, so memory doesn't grow, and ad-hoc questions become `sqlite3` queries.
  Downside: a schema to maintain (plain `sqlite3` from the standard library, no SQLAlchemy)".
- **Q3, 2026-11-08 12:21.** "A. Name it for the whole watchdog, start with the samples only
  (recommended). The file becomes `/var/lib/soundtouch-watchdog/watchdog.sqlite`. [31] creates the
  `sample` table and a schema-version table, so later tables can be added through numbered
  migrations. `state.json` stays as it is."
- **Q4, 2026-11-08 12:22.** "A. Off by default; when switched on, every speaker that `/networkInfo`
  reports on Wi-Fi, with an exclude list (recommended). A setting turns sampling on per site;
  site-a sets it in its host config, while site-b and site-c stay off. When it's on, each pass
  reads `/networkInfo` from the speakers on the AfterTouch list and samples those connected over
  `wlan0`." and "Also, a Wi-Fi box that is completely unreachable can't report its interface, so it
  keeps the Wi-Fi status from its last good read (stored in the database)."
- **Q5, 2026-11-08 12:24.** Answer "B - and make nicr html mails that looks also good on different
  devices like tablet or mobile - that should apply to ALL mails from the watchdog. at the moment
  the mails are ugly." Option B: "A plus an alert when a speaker's link goes bad. For example, more
  than 20 lost minutes in an hour raises a `wifi-link` finding through the normal alert path (streak,
  re-check, cooldown, recovery)." Option A, which B includes: "Once a day at a set local time
  (default 07:00): the last seven complete days as the table you pasted, with the legend, and
  yesterday's figures in the subject. The new switch `wifi_report` in both message sections defaults
  to email on and ntfy off ... a `soundtouch-watchdog wifi report [--since ...]` command prints the
  same table on demand."
- **Q6, 2026-11-08 12:25.** "A. HTML first, then [31] (recommended)." HTML mails are on main
  (3ec515a).
- **Timeline requirement, 2026-11-08 12:27.** "and for the wifi email - make it nice, so the user
  can really easy see whats going on, like channel changes, dropaouts, not reachable and so on - per
  device a timeline"
- **wifi-link versus unreachable, 2026-12-05.** "wifi-link früh, verdeckt unreachable (empfohlen)" -
  "Bei einem WLAN-Ausfall kommt die frühe wifi-link-Mail; solange wifi-link für diesen Lautsprecher
  gemeldet ist, wird dessen spätere unreachable-Mail zurückgehalten. Der unreachable-Zähler läuft im
  Hintergrund weiter: kommt das WLAN zurück, der Lautsprecher bleibt aber unerreichbar (z. B. Radio
  nicht bereit), folgt die unreachable-Mail sofort. Vorteil: eine Mail pro Ausfall, und zwar die
  frühe. Nachteil: erste Regel im Code, bei der eine Befundart eine andere beeinflusst (im Code
  gelesen: heute keine); beim Standort-Modus (unreachable_scope = "site", zuhause aktiv) muss ein
  verdeckter Lautsprecher aus der Standort-Mail herausgenommen werden."
- **Older rules this touches.** 2026-09-28, M2 outline review: "answers but the radio source is not
  READY" counts on the SAME streak as "did not answer" (`unreachable`). 2026-09-28 12:47, on the
  unreachable threshold: "Owner: keep 18." (the replay showed 18 "only clears the sleeping WiFi
  speaker"). Owner rule 2026-12-04: at most one message an hour per notifier (`domain/floor.py`).

## 1. Goals and non-goals

Goals:

- Sample every Wi-Fi speaker once a minute from inside `serve`, without a timer or script outside
  the watchdog.
- Keep 14 days of samples in `<state dir>/watchdog.sqlite` (the service's state dir is
  `/var/lib/soundtouch-watchdog`), with numbered migrations, and import the existing JSONL once.
- Mail a daily report (07:00, last seven complete days) that shows per speaker, per day and per hour
  what happened: link changes, dropouts, not reachable, gaps. Every state has a legend entry, a text
  symbol and a table view; colour is never the only carrier.
- Raise `wifi-link` early through the normal alert path, and hold back the same speaker's
  `unreachable` alert while `wifi-link` is alerted, so one fault sends one mail.
- `soundtouch-watchdog wifi report [--since DATE]` prints the report on demand.

Non-goals:

- No history beyond the samples (the pass history stays out, Q3).
- `state.json` is not moved into the database (Q3).
- No sampling at site-b or site-c (Q4); their containers run the watchdog (since 0.3.1, measured
  2026-12-18) with sampling off, as `[watchdog.wifi] enabled` ships. site-c still
  carries an older copy of the sampler script with an empty speaker list (read 2026-12-05); retiring
  it belongs to that machine repo, not to this item.
- No ad-hoc probe command (the old `--stdout`); a later item if wanted.
- No new finding kind for a changed ssh host key (section 5.3 handles it inside the report).

## 2. Facts this rests on, and how each was established

- **Measured 2026-12-05 (coordinator, from the site-a JSONL):** samples 2026-11-21 to 2026-12-05,
  60894 samples, 3 speakers (Speaker A, Speaker B, Speaker C): 6 lost samples in total, 0 clock-hours
  with more than 20 lost minutes. Whether the speakers were asleep in that time was NOT checked. With
  6 lost samples in total, no sliding 60-minute window can hold more than 6 either (inferred).
- **Read 2026-12-05 from `site-a/soundtouch_wifi_sampler.py` and `soundtouch_wifi_report.py`:** a
  sample is TCP connect to port 8090 within 3 s, then ONE ssh login running
  `iw dev wlan0 link; echo ===STATION===; iw dev wlan0 station dump` (ConnectTimeout 8, subprocess
  timeout 30, `StrictHostKeyChecking=no`, `UserKnownHostsFile=/dev/null`). Lost = ssh did not get in;
  slow = ssh got in, port 8090 did not answer within 3 s; never added together. Link key
  `<last BSSID octet>@<MHz>`. `tx_failed` growth is summed across counter resets (a reset counts as a
  reconnect). The timer runs on a wall-clock grid (`OnCalendar=*:*:00`, `AccuracySec=1s`, not
  persistent); the report timer at 07:00 is persistent. The sampler's comment counts "about 1400
  logins a day" per speaker.
- **Measured 2026-10-16 (clock-repair plan):** `ConnectTimeout` covers only connect and banner; an
  ssh to a speaker on flaky Wi-Fi hung the keeper until systemd killed it. Every ssh call needs a
  subprocess timeout plus `ServerAliveInterval=5`, `ServerAliveCountMax=2`.
- **Run here 2026-12-05 (curl from the home site's service container):** `GET :8090/networkInfo`
  returns `<networkInfo wifiProfileCount="1"><interfaces>` with one `<interface>` element per
  interface, attributes `type`, `name`, `macAddress`, `ipAddress`, `state` and, on a Wi-Fi interface,
  `ssid`, `frequencyKHz`, `signal`, `mode`. A Wi-Fi speaker: `eth0` `NETWORK_ETHERNET_DISCONNECTED`,
  `wlan0` `NETWORK_WIFI_CONNECTED` with its address, `frequencyKHz="5560000"`,
  `signal="EXCELLENT_SIGNAL"`; `wlan1` `NETWORK_WIFI_DISCONNECTED`. A wired speaker: `eth0`
  `NETWORK_ETHERNET_CONNECTED` with its address, `wlan0` `NETWORK_WIFI_DISCONNECTED` with an empty
  address. So the decided detection holds. The plan's first task still commits both captures (MACs
  replaced) as parser fixtures.
- **Read in code 2026-12-05:** `serve` is one thread that runs one pass per tick; a pass may work up
  to `pass_deadline_s` (300 s) plus the notifiers' budgets, and a pass past its deadline ends the
  process with `os._exit(70)`. `run_command` (`adapters/process.py`) buffers a command's whole output
  in memory (`capture_output=True`), with no cap.

## 3. Shape of the change

```
                      serve process
  +-------------------------------------------------------------+
  | main thread: ServeLoop (site / station / recheck passes)     |
  |   site pass: reads /networkInfo (when wifi.enabled)          |
  |              writes wifi_speaker rows        --+             |
  |              reads LinkWindow per speaker    --|--+          |
  |              -> wifi-link findings, coverage   |  |          |
  |              -> fold (mask rule) -> messages   |  |          |
  |              -> daily report part when owed    |  |          |
  |                                                v  |          |
  | sampler thread: every 60 s on the grid   watchdog.sqlite     |
  |   reads wifi_speaker  ---------------->  (WAL, own file)     |
  |   TCP :8090 + ssh iw  (bounded pool)                         |
  |   writes sample rows  ---------------->                      |
  +-------------------------------------------------------------+
  wifi report (CLI, separate process): read-only connection, same file
```

New and changed parts (proposal for the file layout):

- `adapters/speaker/ssh.py`: the generic speaker-ssh adapter, extracted from `ssh_clock.py`
  (section 5). `ssh_clock.py` keeps only the ntpd command and its result.
- `adapters/speaker/wifi_probe.py`: one sample of one speaker (TCP, then ssh `iw`), and the `iw`
  parsers ported from the old sampler.
- `adapters/speaker/reader.py`: a sixth GET, `/networkInfo`, only while sampling is on.
- `adapters/store/sqlite.py`: the database (open, migrations, writes, the bounded reads).
- `application/sampler.py`: the sampler thread (grid, pool, retention, import at start).
- `application/wifi_report.py`: builds the report document from the store, one speaker at a time.
- `domain/wifi.py`: pure rules: lost/slow classification, the `LinkWindow` summary, the `wifi-link`
  finding, its coverage, the timeline cells.
- `domain/findings.py`: `FindingKind.WIFI_LINK = "wifi-link"`.
- `domain/policy.py`: the mask rule (section 8).
- `domain/message_part.py`: `MessagePart.WIFI_REPORT = "wifi_report"`.
- `domain/mail_document.py`: `Table`, `Timeline` and `Legend` blocks (section 9.3).
- `adapters/notifiers/html_mail.py`, `domain/mail_text.py`: render them.
- `adapters/cli/commands/wifi.py`: `wifi report`.
- `defaultconfig.d/68-watchdog-reachability.toml`: the new settings (section 10).

## 4. The sampler (proposal)

### 4.1 Cadence

- Every 60 s on a wall-clock grid: a round starts at each full minute, as the old timer does. Reason
  (from the old timer's comment, measured there): a cadence counted from the last run drifts (68, 70,
  73, 94, 110 s were measured), and on a drifting cadence a missing minute cannot be told from a
  missed measurement. On the grid, a minute without a row is a gap, unambiguously.
- A sample's `ts` is the grid minute (integer epoch seconds), not the moment the probe ran; the
  probe's own duration is kept in `took_ms`.
- A round that overruns its minute makes the sampler skip to the next grid minute after it ends; the
  skipped minute is a gap, never a catch-up row (the old timer is not persistent for the same
  reason). Each overrun logs one warning.
- Cost: one TCP connect and one ssh login per Wi-Fi speaker per minute, 1440 logins per speaker and
  day, the same as today (the home site: 3 speakers, 4320 logins a day). The interval is a setting
  (`sample_interval_s`), restricted to divisors of 3600 so the grid and the hourly cells line up.

### 4.2 Why a thread, and its bounds

The serve loop is single-threaded and a pass can work for minutes (300 s deadline plus notifiers).
The minutes the sampler exists for are exactly the ones in which speakers time out and passes run
long, so sampling between passes would go blind during the event. The sampler therefore runs on its
own daemon thread inside `serve`:

- It touches neither the state file nor the state lock. Its only shared resource is the database.
- Parallelism: one round probes the Wi-Fi speakers on a pool of at most `max_parallel` (default 8)
  workers; one speaker is never probed twice at once.
- Per speaker the worst case is `tcp_timeout_s + ssh_timeout_s` (3 + 30 = 33 s at the defaults). The
  settings refuse `tcp_timeout_s + ssh_timeout_s >= sample_interval_s`. More speakers than
  `max_parallel` run in waves; waves times 33 s past the interval show up as overruns (gaps) and
  warnings, not as an error.
- Stop: the serve stop signal also stops the sampler; it finishes its running round, bounded by one
  speaker's worst case (33 s), which is below every pass's stop latency (`stop_latency_s`, at least
  300 s), so the unit's `TimeoutStopSec` needs no change. A pass past its deadline ends the process
  with `os._exit(70)`, which kills the sampler mid-round; SQLite rolls back the unfinished
  transaction on the next open, so at most one round is lost.
- A round that raises (any `Exception`) is logged and the next round runs; it never ends `serve`. If
  the thread dies anyway, the main loop sees it dead between passes, logs an error and starts a new
  one (at most once per site pass).

### 4.3 What one sample holds

The old JSONL fields, plus three:

| Column            | From                                    | Note                                                       |
|-------------------|-----------------------------------------|------------------------------------------------------------|
| `ts`              | grid minute                             | integer epoch seconds                                      |
| `device_id`       | `wifi_speaker`                          | the speaker's id (the old record had only `name` and `ip`) |
| `name`, `ip`      | `wifi_speaker`                          | as read on the last site pass                              |
| `reachable`       | TCP connect to :8090 within 3 s         | the same test as the old sampler and the preset guard      |
| `ssh_outcome`     | the ssh call                            | `ok`, `lost`, `hostkey`, `unusable` (new, section 4.4)     |
| `connected`       | `iw dev <if> link`                      |                                                            |
| `bssid`, `ssid`   | `iw dev <if> link`                      |                                                            |
| `freq_mhz`        | `iw dev <if> link`                      |                                                            |
| `signal_dbm`      | station dump (link view as fallback)    |                                                            |
| `signal_avg_dbm`  | station dump                            |                                                            |
| `tx_bitrate_mbit` | station dump (link view as fallback)    |                                                            |
| `rx_bitrate_mbit` | station dump                            |                                                            |
| `tx_retries`      | station dump                            |                                                            |
| `tx_failed`       | station dump                            |                                                            |
| `tx_packets`      | station dump                            |                                                            |
| `rx_packets`      | station dump                            |                                                            |
| `inactive_ms`     | station dump                            |                                                            |
| `error`           | ssh's stderr, one line, at most 200 ch. | as the old `error`                                         |
| `took_ms`         | the probe's wall time                   | new                                                        |

The interface name in the `iw` command comes from `/networkInfo` (today hard-coded `wlan0`).

### 4.4 Lost, slow and the outcomes that are neither

- `ok`: ssh got in and ran `iw` (exit 0).
- `lost`: ssh could not get in or ran out of time: exit 255 that is not a host-key refusal, or the
  timeout (124). This is today's "lost", so imported and new samples count alike.
- `hostkey`: ssh refused because the speaker's host key changed (stderr names "REMOTE HOST
  IDENTIFICATION HAS CHANGED", as `ssh_clock.py` already detects). Not lost: section 5.3.
- `unusable`: the ssh program could not be started (126, 127), or any other local failure. Not lost:
  it says nothing about the link.

A sample counts **lost** when `ssh_outcome = lost`; **slow** when `ssh_outcome = ok` and
`reachable = 0`. Lost and slow are never added together (as today). `hostkey` and `unusable` samples
are **not link-informative**: they count as gaps for the `wifi-link` rule. The report tells
a `hostkey` sample as "no login" and an `unusable` one as "check failed" (17.5).

## 5. The generic speaker-ssh adapter (proposal)

### 5.1 Extraction

`ssh_clock.py` holds today: the argv (options, `-F /dev/null`, quoted `UserKnownHostsFile`), the
`known_hosts` path check, the host-key-changed detection with its `ssh-keygen -R` fix, the bounded
run and the one-line tail. All of that moves to `adapters/speaker/ssh.py` as `SpeakerShell` with one
method, `run(ip, command, *, timeout_s) -> ShellResult` (exit code, bounded stdout and stderr tail,
`host_key_changed`, `fix`). `SshClockSetter` and the Wi-Fi probe both call it. Behaviour of the clock
repair is unchanged; its tests stay as they are and must stay green.

### 5.2 Where its settings live

`ssh_user` and `ssh_binary` sit in `[watchdog.repair.clock]` today. Two users of one ssh setup need
one home: a new `[watchdog.ssh]` table with `user` and `binary`, read by both. The old keys in
`[watchdog.repair.clock]` are refused at load with a message naming the new ones (the precedent:
`heartbeat.start_message`, refused with a message naming its new place). `ssh_timeout_s` stays per
user (`repair.clock.ssh_timeout_s`, `wifi.ssh_timeout_s`): the two calls have different jobs. This
breaks a host config that sets the old keys; the owner chose this (section 16, decision 3).

### 5.3 known_hosts, first contact and a changed host key

- One `known_hosts` beside the state file, shared with the clock repair, `accept-new` as today: the
  first contact learns the key, every later one checks it.
- First contact is serialised: a speaker whose address is not yet in `known_hosts` (checked once per
  process per address with `ssh-keygen -F <ip> -f <known_hosts>`, then cached) is contacted under one
  process-wide lock, so no two ssh processes append to the file at once. Afterwards the file is only
  read. Without the lock, concurrent appends are probably safe (one short line per write in append
  mode), but that is argued, not measured, and the lock costs one serial login per new speaker.
- A changed host key (a speaker reset, or a DHCP move that put another box at the address) gives
  `ssh_outcome = hostkey` every minute until it is resolved. It must not read as a lost link, so it
  is not lost (section 4.4), and the `wifi-link` rule treats those minutes as gaps: the key is held,
  neither raised nor cleared. The TCP test still runs, so `reachable` keeps being recorded. It is
  reported, not alerted: one warning per speaker and local day in the log, a "no login" count in the
  report table, and an event line with the fix (`ssh-keygen -R <ip> -f <known_hosts>`, pasteable, as
  the clock repair words it).

### 5.4 Bounded output and time

- Every call keeps the timeout and keep-alive rule measured on 2026-10-16.
- Output is capped: at most 64 KiB of stdout and 16 KiB of stderr are kept per call; past the cap the
  process is killed and the sample is `unusable` with "output over the cap". `iw` prints about 1 KB
  for one station (estimate from the parser's fixtures, not measured on a speaker). `run_command`
  has no such cap today; the extraction adds it and the clock repair gets it too (the same unbounded
  buffer sits under it now).

## 6. /networkInfo and the set of Wi-Fi speakers (Q4 decided; details proposal)

- With `wifi.enabled = false` (default) nothing below happens and no ssh login is made.
- With it on, every site pass adds `GET /networkInfo` to each speaker read (inside the speaker's
  existing budget), skipping speakers on the exclude list. Excludes match a speaker's name or its
  device id.
- A speaker whose answer shows its active interface on Wi-Fi and connected (per Q4: `wlan0`,
  `NETWORK_WIFI_CONNECTED`; to be confirmed by the capture, section 2) is a Wi-Fi speaker. The pass
  writes `wifi_speaker(device_id, name, ip, interface, wifi, read_at)`.
- A speaker that does not answer keeps its last row (Q4: "keeps the Wi-Fi status from its last good
  read"); only its address is refreshed if the device list names a new one.
- A speaker read as wired is marked `wifi = 0` and is no longer sampled.
- The sampler reads the set at the start of every round, so a change takes effect within a minute of
  the pass that wrote it. An address that changed by DHCP is sampled at the old address until the
  next site pass (at most `site_pass_s`); a host key mismatch there is `hostkey`, not lost.
- Before the first site pass after a start, the sampler uses the rows the last run left, so sampling
  starts without waiting for a pass.

## 7. Storage (Q2, Q3 decided; details proposal)

### 7.1 The file

`<state dir>/watchdog.sqlite`, created by `serve` with mode 0600 in the state directory (0700). Stdlib
`sqlite3`. Each thread opens its own connection. Pragmas on every open: `journal_mode=WAL`,
`synchronous=NORMAL`, `busy_timeout=5000`, `foreign_keys=ON`, `cache_size=-2000` (2 MB);
`auto_vacuum=INCREMENTAL` is set when the file is created. SQLite 3.30 or newer is required (window
functions and `FILTER`); the open refuses an older library with a message naming the version.

### 7.2 Schema version 1

```sql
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
```

The primary key `(device_id, ts)` is the decided index on (speaker, time). `wifi_speaker` holds the
last Wi-Fi status that Q4 puts in the database; `import_done` makes the import run once.

### 7.3 Migrations

- `MIGRATIONS` is an ordered tuple of `(version, sql)`; version 1 is the schema above. On open, every
  migration above the stored version runs in its own transaction, which also writes its
  `schema_version` row. A new table later is migration 2, and so on.
- A file whose version is higher than the code knows (a downgrade) is not touched: sampling is off
  for that run, an error is logged, `self-check` reports it, and the passes run on (wifi-link keys are
  held, since nothing can be read).

### 7.4 Retention

Once an hour the sampler thread deletes, per device id, the rows older than `retention_days` (default
14) days (`DELETE FROM sample WHERE device_id = ? AND ts < ?`, served by the primary key), then runs
`PRAGMA incremental_vacuum`. Size estimate, not measured: about 120 bytes a row, so 3 speakers times
14 days is about 60000 rows and under 10 MB.

### 7.5 One-time import of the old JSONL (not built)

**Dropped by the owner on 2026-12-27.** The report shows seven days and samples are kept for 14, so
a site's own samples fill the report within a week and an import would help only for those days. The
`import_done` table is in schema version 1 and stays empty. The rest of this section, the import
steps of section 14 and the import tests of section 15 describe what was proposed.

- Setting `wifi.import_jsonl` (default empty: no import; the home site sets
  `/var/log/soundtouch-wifi/samples.jsonl`). On the first start with sampling on, before the sampler
  thread starts, the live file and its rotations (`.N`, `.N.gz`) are read line by line (gzip
  streamed), in batches of 1000 rows per transaction.
- The old record has no device id. It is mapped by its `ip` to the device id of the last-known-good
  that has that address (state.json baselines); an `ip` no baseline holds is skipped and counted.
  `ts` is floored to its minute; `ssh_ok` maps to `ok` or `lost`; a torn line is skipped and counted.
  Rows already present (same device and minute) are ignored, so a second run adds nothing.
- `import_done` records the source path, rows and skipped; the start log line names them. An import
  that fails part-way rolls back its open batch, logs the error and is retried on the next start
  (what it already committed is kept; the duplicates rule makes the retry safe).
- The unit sandbox (`ProtectSystem=strict`) leaves `/var/log` readable; the old files are 0644
  (logrotate `create 0644 root root`), so the service user can read them (read from the site-a
  repo, not checked on the host).

### 7.6 Damage

- At `serve` start the file gets `PRAGMA quick_check`. A file that fails it, or is not a database,
  is moved aside as `watchdog.sqlite.corrupt-<UTC time>` (with its `-wal` and `-shm`), a new one is
  created, and the owner is told through the existing corrupt notice (`corrupt_state` switch), worded
  for the database. Proposal: the corrupt-state notice is reused rather than adding a switch.

## 8. The wifi-link finding and the mask rule

### 8.1 What the pass reads

Every site pass and every recheck asks the store, per Wi-Fi speaker, for one `LinkWindow` over the
last 60 minutes ending at the pass: informative samples, lost samples, missing minutes (grid minutes
with no row or a non-informative one), the outcomes of the latest `link_back_samples` grid minutes,
and the latest link key. Two bounded SQL queries per speaker; nothing grows with the window.

### 8.2 The rule (threshold decided as an example, the window proposal)

`wifi-link` is found for a speaker when both hold:

1. more than `thresholds.wifi_link` (default 20) of the samples in the last 60 minutes are lost, and
2. the link is not back: NOT (the latest `link_back_samples` (default 10) grid minutes all hold an
   informative sample and none of them is lost).

Detail: `lost 27 of 58 sampled minutes in the last hour; link 5f@5300`. Fix: "Look at the speaker's
Wi-Fi: the access point it uses (link column of the daily report), the distance, interference. A
speaker that is switched off or unplugged reads the same as a lost link."

**Sliding hour, not clock hour.** A clock hour misses an episode that straddles the full hour: 30
lost minutes from 09:45 to 10:15 are 15 and 15, below 21 in both hours, and never alert. A sliding
window fires as soon as any 60 minutes hold 21 lost samples, about 21 minutes into a total outage,
wherever the hour boundary falls. The report keeps clock hours for its cells, where alignment helps
the reader. The measurement of 2026-12-05 (0 clock-hours over 20) also holds for the sliding window,
since only 6 samples were lost in total.

**Why clause 2.** Without it, a sliding window still holds 21 or more lost minutes for up to 40
minutes after the link came back, and the mask (8.4) would keep the unreachable alert back that long,
against "kommt das WLAN zurück" and "folgt die unreachable-Mail sofort". With it, ten good minutes in a
row end the finding. A flapping link keeps the finding as long as it keeps dropping within every ten
minutes.

### 8.3 Coverage and counting

- `counted_in_passes` is `False` for `wifi-link`, as for `notifier-failing`: its threshold is counted
  in lost minutes where the finding is made, so the fold arms it on the first pass that finds it.
  The confirm hold (`confirm_hold_s`) and the cooldown apply as to every kind; the recheck re-reads
  the window. The key's `streak` still counts passes, for the message's "for N passes".
- `Observed.covers(wifi-link, X)` (absence clears the key) when ANY of:
  - the rule's absence is certain: lost plus missing minutes in the window are at most the threshold
    (even if every missing minute had been lost, it would not be found), or the link is back
    (clause 2 holds on informative samples);
  - the speaker was read as wired on this pass (a wired speaker has no Wi-Fi link to be faulty).
- Not covered (held as it is): too many gaps to decide (the sampler stopped, the database could not
  be read, a changed host key), or a speaker that is in the set but did not answer `/networkInfo`
  and has no decisive window.
- Sampling switched off, or a speaker added to the exclude list: its `wifi-link` keys are dropped
  without a message, owing nothing, as `unreachable` keys of the other scope are dropped when the
  scope changes (a rule no longer in force).

### 8.4 The mask rule (decided 2026-12-05; exact wording proposal)

Definitions, evaluated on the keys as THIS pass leaves them (the wifi-link keys are folded before the
unreachable keys, so a wifi-link alert that falls due in the same pass masks at once):

- `masked(X)`: the key `(wifi-link, X)` is alerted (`alerted`) or its first alert is owed (`due_at`
  set), and it has not cleared (`cleared_at` is unset).
- Per speaker scope: the key `(unreachable, X)` is folded as usual (its streak keeps counting, its
  confirm hold runs), but while `masked(X)` its alert is never made due: `_arm` returns "not due" at
  the last step and leaves the state otherwise as it computed it. An alert already delivered or owed
  before the mask began is not taken back (it cannot be unsent); recoveries are not affected.
- When `masked(X)` ends (the link is back, or wifi-link cleared) and the pass still finds X
  unreachable at or above its threshold, the alert is due on that same pass: the confirm hold kept
  running while masked, so it has already passed, and the cooldown rules apply as always. That is
  the decided "folgt die unreachable-Mail sofort".
- A masked unreachable key that clears before the mask ends never alerted, so it owes nothing: the
  owner received the wifi-link alert and its recovery for the whole fault.
- Not masked: a wifi-link that is only pending (in its hold), cooling down without an alert in this
  episode, or unrouted. In those cases `unreachable` alerts as today.
- Site scope (`unreachable_scope = "site"`, active at home): every unreachable speaker still grows
  the one site streak, masked or not (the background counting). The site alert lists only the
  unmasked speakers; when every unreachable speaker of the pass is masked, the site alert is not made
  due on that pass. When a masked speaker's mask ends and it is still unreachable, the site alert
  arms at once as above, unless the site key is cooling down from an alert within `cooldown_s` (one
  alert per cooldown for the whole site is what site scope means). See section 13, point 2.
- Routing guard: the mask is only correct where everyone who would get the unreachable alert also
  gets the wifi-link alert. At load, if a notifier carries `unreachable` alerts but not `wifi-link`
  alerts (its `alerts` switch on, `wifi-link` in its `muted_kinds`), the mask is switched off for the
  run and a warning names that notifier. Without the guard, muting `wifi-link` on email would leave
  email told nothing about the fault.

## 9. The daily report

### 9.1 When it goes out (proposal)

- A new message part, `wifi_report`, in `[watchdog.messages.email]` (default `true`) and
  `[watchdog.messages.ntfy]` (default `false`), as decided.
- It is owed from `report_at` (default `07:00`) in the message time zone (`alerts.timezone`, empty =
  the host's) each day, for the seven complete local days before that day, until a notifier that
  carries it took it. It rides the next pass message, as clock repair reports do: the first site
  pass at or after 07:00 sends it, alone or with whatever else is due. It has its own limit, one a day by
  the day the state keeps, apart from the hourly floor (owner rule 2026-12-04): a message sent at
  06:40 does not hold it, and an alert that falls due at 07:20 is sent at once. What else is due at
  07:00 goes with it, and that message then starts the hourly floor.
- What was delivered is recorded in `state.json` as the last reported day, by the same compare and
  mark the clock reports use, so the record of a delivery stays one write under the state lock. This
  is a new field in `state.json`; Q3 keeps the file where it is (see section 13, point 5).
- A watchdog that was down at 07:00 sends the report on its first pass after starting (as the old
  timer is persistent). After several missed days it sends one report, the latest; it covers seven
  days anyway.
- The recorded day is put back only when it lies after yesterday: then a clock a day or more ahead
  made it. Any earlier record stays, so a `report_at` moved later on the same day, or a clock some
  hours behind that is then set right, does not send a day's report twice.
- A send that failed but reached at least one recipient settles the report, and only the report:
  whatever else the message carried stays owed. The log says how many of how many were reached.
- A notifier that refuses the message with the report is sent the rest of it without the report in the
  same pass, in what the first send left of its budget, and what it then takes counts as delivered to
  it. After a send that used the whole budget, that ended without an answer or that reached somebody,
  there is no second one: the notifier's next message goes without the report, and an alert another
  notifier took by then reaches it only with a reminder that goes out without the report.
- A refused report stays owed and is tried again, with whatever is due by then, at most once per
  `min_interval_s` for that notifier, and never in the pass right after. This is kept in memory, so a
  restart tries it once more at once.
- A store that cannot be read (locked, damaged or of another version), a read that takes too long and
  any other error while the report is built cost the report only, never the pass: one log line a day
  per reason, and a new try as rarely as after a refusal. One row holding a value its column
  cannot mean, such as a text for the signal, is damage too.
- No samples at all on the day: the report still goes out, its subject says
  `Wi-Fi 2026-12-04: NO SAMPLES - is sampling running?`, as the old report does.

### 9.2 Subject and summary

- Alone: `[Home] soundtouch-watchdog: Wi-Fi 2026-12-04: Speaker B lost 1 slow 0, Speaker A lost 0 slow
  2, Speaker C no samples`: in the order of 17.2, in minutes, eight speakers at most, then `+N more`.
  What "lost" and "slow" leave out follows in brackets, as in 17.5.
- With a pass digest: the digest's subject first, then `; Wi-Fi 2026-12-04: ...`, joined by
  `Message.followed_by` as other parts are. The summary line gets the words `Wi-Fi report` and the
  day's dropout count, with the minutes without an answer when there were any, and the date; the hidden
  preview text the same.
- The day is named everywhere and never called yesterday: a report sent between midnight and
  `report_at`, after an outage, is about the day before yesterday.

### 9.3 Content and the new blocks

Per speaker, three views of the same days:

- **Day table** (`Table` block): the old columns and the signal, one row per day: day, samples (and
  the day's expected count), median and weakest reading in dBm (`-` where unknown), lost, slow, no
  login, tx_failed+, resets, links (`5f@5300:1438 a2@2437:2`).
  Expected samples are computed from the real local day length (1380, 1440 or 1500 at 60 s), not a
  fixed 1440, at the interval the day was sampled at (17.3). A column `offwifi` follows `slow` when a
  speaker answered while on no Wi-Fi network, and `nocheck` follows `nologin` when a check failed (17.5).
- **Timeline** (`Timeline` block): one row per day, one cell per local clock hour. A cell shows the
  worst state of its hour, by this precedence, each with a letter, a word and a colour:

  | Letter | Word          | Meaning in the hour                                 |
  |--------|---------------|-----------------------------------------------------|
  | `D`    | dropout       | at least one lost sample (the Wi-Fi link was gone)  |
  | `N`    | not reachable | link up, port 8090 did not answer within 3 s (slow) |
  | `W`    | not on Wi-Fi  | the login worked; the radio is on no network        |
  | `C`    | link change   | the access point or channel (`bssid@MHz`) changed   |
  | `?`    | no login      | the ssh login failed (host key); link unknown       |
  | `F`    | check failed  | no usable answer for another reason; link unknown   |
  | `.`    | ok            | every sample fine, one link                         |
  | `-`    | no samples    | the sampler recorded nothing in that hour           |

- **Events** (inside the `Timeline` block): text lines per speaker and day, in time order: dropout
  spans with their lost count (`08:12-09:41 dropout, 27 of 90 minutes lost`), link changes
  (`09:44 link 5f@5300 -> a2@2437`), not-reachable spans, a changed host key with its fix. A span is a
  run of minutes with at most 5 minutes between two hits.
- A `Legend` block once, above the first speaker: the letters with word and meaning, and the
  table columns; `W` and its column only when the report has them.

**The bound.** Per speaker and day: one table row, at most 25 timeline cells (one per local hour; 24,
or 23 and 25 on the daylight saving days), and at most 8 event lines plus one `+N more events` line.
A report of S speakers and D days (`report_days`, default 7) holds at most S x D x (1 + 25 + 9)
entries, whatever the retention or the number of events. At the home site: 3 x 7 x 35 = 735 entries.

**Plain text** (sample, the mail-preview data; widths fixed, one character per hour):

```
Wi-Fi per speaker and day on Home, 2026-11-28 to 2026-12-04.

Legend: D dropout (Wi-Fi link gone)  N not reachable (port 8090 silent)
        C link change (access point or channel)  ? no ssh login
        . ok  - no samples
Signal: median and weakest reading of a day in dBm, closer to 0 is stronger:
        good -65 or better, fair -66 to -70, weak -71 to -76, very weak -77 or worse
Table:  samples = checks made of those expected, one every 60 seconds
        lost = checks without Wi-Fi, slow = on Wi-Fi but no answer, nologin = no ssh login
        tx_failed+ = failed sends the speaker counted, resets = times that count began anew
        links = last byte of the access point's address @ MHz : checks on it

Speaker C
              0     6     12    18   23
  2026-12-04  ........DD..C...........  lost 27  slow 0  links 5f@5300:1380 a2@2437:33
  2026-12-03  ........................  lost 0   slow 0  links 5f@5300:1440
  ...
  events 2026-12-04:
    08:12-09:41 dropout, 27 of 90 minutes lost
    09:44 link 5f@5300 -> a2@2437

day         speaker    samples    median  weakest  lost  slow  nologin  tx_failed+  resets  links
2026-12-04  Speaker C  1413/1440  -68     -79      27    0     0        310         2       5f@5300:1380 a2@2437:33
...
```

**HTML** (renderer `html_mail.py`, the [36] look): one card per speaker, its badge ALERT-red when
yesterday had a dropout, OK-green otherwise. Inside the card: an hour ruler (0, 6, 12, 18), then a
table of D rows by up to 25 cells, each cell about 12 px wide with its letter centred in it on a
background colour, so 25 cells and the day label fit a 360 px phone. Colours: dropout the critical
`#d03b3b` with white text; not reachable an amber with dark text; link change a light blue with dark
text; no login a light grey with dark text; ok a very light grey with a grey dot; no samples white
with a grey dash. Each pair must reach 4.5:1, checked by a test. Below the grid the events list and
the day table. The letter and the legend carry the meaning; colour only helps the eye.

`mail-preview` gains a Wi-Fi report page and a worst case (8 speakers, 7 days, every cell state,
long names, 20 events on one day to show the cap) and a report riding an alert digest.

### 9.4 `soundtouch-watchdog wifi report`

`wifi report [--since DATE] [--days N] [--json]`: prints the plain text above, from a read-only
connection. It builds the whole report first and prints it once. Default: the `report_days` complete
local days before today. `--since` takes an ISO date or local date and time and ends at today's
midnight. Exit codes: 0 printed with samples, 1 no samples in the window, 2 an error (no database,
unreadable, a newer schema, a bad `--since`), 78 a config error. `--json` prints the envelope `{ok, command, data, skipped}` with the day rows,
cells and events; on failure an `ok:false` envelope. A count of samples says so in its key
(`lost_samples`), and `minutes` is a time. The radios a speaker used past the twelfth are one link with
`others` true and neither address nor channel. It must run as the service user (the
database is in the 0700 state directory, and a WAL file needs its `-shm` writable to be read).

## 10. Configuration (proposal)

New shipped file `defaultconfig.d/68-watchdog-reachability.toml`, commented like its siblings. This
is the proposal; that file and `CONFIG.md` hold the keys and defaults that were built:

```toml
[watchdog.wifi]
enabled = false            # sample the Wi-Fi speakers; turn on per site in its host config
exclude = []               # speaker names or device ids never sampled
sample_interval_s = 60     # 30..3600, a divisor of 3600; on the wall-clock grid
tcp_timeout_s = 3.0        # > 0, <= 30: port 8090 must answer within this to count as reachable
ssh_timeout_s = 30         # 5..120: one ssh call, whole; tcp_timeout_s + ssh_timeout_s < sample_interval_s
max_parallel = 8           # 1..64 speakers probed at once
retention_days = 14        # 1..365
link_back_samples = 10     # 1..60: good minutes in a row that end a wifi-link finding
report_at = "07:00"        # local time (alerts.timezone) the daily report is owed from
report_days = 7            # 1..14 complete days in the report, < retention_days
import_jsonl = ""          # not built (section 7.5)

[watchdog.ssh]
user = "root"              # moved from [watchdog.repair.clock] ssh_user
binary = "ssh"             # moved from [watchdog.repair.clock] ssh_binary
```

Elsewhere:

- `[watchdog.thresholds] wifi_link = 20` in `63-watchdog-alerting.toml`: lost minutes in the last
  60 that must be exceeded, not passes (the comment says so, as `notifier_failing`'s does). It sits
  there because the alert policy requires a threshold for every kind.
- `[watchdog.messages.email] wifi_report = true`, `[watchdog.messages.ntfy] wifi_report = false`.
- `muted_kinds` accepts `"wifi-link"`.
- The home site's host config: `enabled = true`, `import_jsonl =
  "/var/log/soundtouch-wifi/samples.jsonl"`.

## 11. Memory bound, per component

Peak memory must not grow with the 14-day window or the number of samples. Per component, what is
held per item and what grows:

- **Sampler round:** per speaker one sample record and at most 64 KiB plus 16 KiB of ssh output;
  at most `max_parallel` speakers at once. Grows with `max_parallel`, nothing else.
- **Store writes:** one round's rows per transaction. SQLite's page cache is capped at 2 MB.
- **Retention:** one `DELETE` per speaker, executed inside SQLite; nothing is loaded.
- **Import:** one line at a time, at most 1000 rows per batch; gzip streamed. Grows with nothing.
  (The old `load_records` reads whole files into a list; that is not ported.)
- **Site pass:** per Wi-Fi speaker one `LinkWindow` (a few counts plus `link_back_samples` outcomes).
  Grows with the number of Wi-Fi speakers.
- **Report:** one speaker at a time, one streaming query per speaker over all days, ordered by time
  (from 12 hours before the first day to 3 hours after the last, which tell the interval the samples
  were taken at). The fold holds per speaker the previous sample, one `DayRow`, at most 25 cells and
  at most 9 event lines. The document holds at most S x D x 35 entries (section 9.3). Grows with
  speakers and `report_days`, never with retention or events.
- **`wifi report` command:** as the report; the text and `--json` both hold the whole document,
  bounded as above by its days times speakers. A long `--since` adds days, at most 365.
- **Proof (test):** `tracemalloc` peak of building the report over a database holding 1 day and one
  holding 14 days of 8 speakers must agree within a small fixed margin.

## 12. Failure modes

- **Database locked:** WAL lets the passes and the CLI read while the sampler writes. A write still
  refused after `busy_timeout` drops that round (a gap) with a warning; a read refused in a pass
  leaves `wifi-link` held for that pass.
- **Database damaged:** section 7.6. **Newer schema:** section 7.3.
- **Disk full:** a refused insert drops the round, logs a warning at most once an hour, and the gap
  holds `wifi-link`. The report shows the gap, and a day with no samples says so in its subject.
  `self-check` reports the age of the newest sample and fails when it is older than five sample
  intervals while sampling is on.
- **ssh hang:** the subprocess timeout and keep-alives bound every call (section 5.4); a hung speaker
  costs its own worker, never the round's others.
- **Changed host key:** section 5.3. **DHCP move:** section 6.
- **Speaker reboot:** a minute or two of `lost`, far below the threshold; the `tx_failed` counter
  restarts at zero and is summed across the reset as today (a reset is counted in `resets`).
- **Clock jumps:** samples carry wall-clock grid minutes. A jump forward leaves a gap. A jump back
  repeats minutes already stored; those rows collide on the primary key and are ignored with one
  warning, so the minutes measured first are kept. The waiting itself runs on the monotonic clock,
  so a jump never makes the thread sleep for an hour.
- **Daylight saving:** samples are epoch seconds, so the sampler is unaffected. The report's days
  are local days of 23, 24 or 25 hours; its cells are 3600 s buckets from local midnight, which stay
  aligned with local hours across the switch because the switch moves by a whole hour. `07:00` exists
  on both switch days in the zones this runs in; the report is owed from the first instant at or after
  07:00 local.
- **Wrong zone:** a container without `TZ` runs in UTC, so 07:00 would be 07:00 UTC; the shipped
  comment of `alerts.timezone` already says to name the zone there, and the report's comment points
  at it.
- **Sampler thread dead:** section 4.2.

## 13. What in the decisions is tense, or not fully possible as worded

These are the points the owner should look at first.

1. **A switched-off or unplugged Wi-Fi speaker raises `wifi-link`, and masks `unreachable`.** No ssh
   and no port 8090 is "lost" whether the radio link failed or the power did. Such a speaker gets the
   early wifi-link mail (its fix text says it may be off) and, by the decided mask, never an
   unreachable mail while it stays off. That fits "eine Mail pro Ausfall, und zwar die frühe", but
   the mail names the Wi-Fi as the suspect for what may be a power fault.
2. **In site scope (active at home) "sofort" cannot always hold.** Site scope keeps one cooldown for
   all speakers. If the site key already alerted for another speaker within `cooldown_s` (6 h), a
   speaker whose mask ends is not announced until that cooldown ends. Only in per-speaker scope is
   "folgt die unreachable-Mail sofort" unconditional (once its own threshold is met).
3. **The sleeping Wi-Fi speaker is unmeasured for ssh.** `unreachable = 18` was kept because it
   "only clears the sleeping WiFi speaker", and "radio not READY" runs on the same streak. If a
   sleeping speaker also drops its ssh for more than 20 minutes in an hour, `wifi-link` would alert on
   every sleep, earlier than the 18 passes that were chosen to stay quiet. The 2026-12-05 figures (6
   lost samples in two weeks) suggest sleep does not cost the ssh login, but whether the speakers
   slept then was not checked. A cheap check before building: compare that fortnight's unreachable
   and radio-not-READY episodes (watchdog log or guard journal) against the lost samples.
4. **Per-notifier muting against a global mask.** The mask is a property of the key, the muting is
   per notifier, so the decided rule would hide the fault from a notifier that mutes `wifi-link` but
   not `unreachable`. Section 8.4 switches the mask off for such a configuration (with a warning).
5. **`state.json` "stays as it is" (Q3) and the report's delivery record.** This design adds one
   field to `state.json` (the last reported day) so the delivery record stays one atomic write under
   the state lock, as the clock reports do. The file stays where it is; its content grows by one
   field. If Q3 meant "no new fields", the record moves to the database and the record becomes two
   writes in two stores.
6. **"Today's fields" (Q2) gains `device_id`, `ssh_outcome` and `took_ms`.** `device_id` is needed
   because the watchdog keys speakers by id, not by the old sampler's own short names;
   `ssh_outcome` is needed so a changed host key is not counted lost (the old sampler never checked
   host keys). The old `ssh_ok` is derivable (`ssh_outcome = 'ok'`).
7. **`/networkInfo` was checked on one Wi-Fi and one wired speaker** (section 2): the decided Wi-Fi
   detection holds.

## 14. Migration and cut-over (proposal)

1. A release with [31] ships with sampling off. Installing it at home changes nothing (deploys stay
   manual, on the owner's word).
2. One step, on the owner's word, in this order, not between 07:00 and the first pass after it:
   - the site-a machine repo disables and removes `soundtouch-wifi-sampler.timer`,
     `soundtouch-wifi-report.timer` and their services in its posthook (`systemctl disable --now`,
     then remove the unit files: the deploy's rsync never deletes a file on the host), and retires
     the two scripts and the logrotate file. That change belongs to the site-a session and repo;
     this repo only documents the step;
   - the watchdog's host config at home gets `[watchdog.wifi] enabled = true` and `import_jsonl`, and
     `serve` is restarted. The import reads the now-frozen JSONL; sampling starts at the next minute.
3. Duplicate mails: none in this order. If the watchdog were switched on first, each morning until the
   old timers stop would bring two reports. A gap of the minutes between the two sub-steps is
   expected and shows as `-` in the timeline.
4. The old JSONL files stay on disk until the owner has seen a report with the imported days in it;
   deleting them is a separate step with its own go.
5. The site-a access-point test ([44] there) reads the imported days from SQL after the cut-over.

## 15. Test strategy

Real modules and seams, no monkeypatching of the watchdog's own internals:

- **Domain, pure:** lost/slow/outcome classification; `LinkWindow` to finding at 20 and 21 lost (the
  `>`), with clause 2 on and off; coverage per branch (certain absence, link back, wired, too many
  gaps, host key); the mask rule per scope: mask begins, holds while the unreachable streak passes
  18, ends with the alert on the same pass, unreachable cleared while masked owes nothing, an owed
  alert is not taken back, a pending or cooling wifi-link does not mask, the routing guard; site scope
  with mixed masked and unmasked speakers and with the site key cooling. Timeline cells per state and
  precedence, the 8-event cap, DST days (Europe/Vienna, 23 and 25 cells, expected samples).
- **Store:** the real `sqlite3` in `tmp_path`: migrations from empty and from every earlier version,
  a newer version refused, retention, the duplicate rule, a damaged file moved aside, the import
  (rotated `.gz`, torn line, unmapped address, run twice adds nothing, failure mid-way).
- **Ssh adapter:** a real executable stand-in for `ssh` in `tmp_path` (as the clock repair tests do):
  output parsed, host key changed (stderr text), exit 255, a stall cut by the timeout
  (`exec sleep 60`), output over the cap, a program that cannot start; first contact serialised.
- **TCP probe:** a real listening socket and a closed port on 127.0.0.1.
- **Sampler thread:** driven by the `Clock` port and a stepped timer as `adapters/memory/serve.py`
  does: grid alignment, overrun skips a minute, a round that raises does not end the thread, stop
  within one round.
- **Report and command:** golden plain text, HTML parsed with `html.parser` (letters in cells,
  legend, contrast pairs computed), subject alone and joined, owed until delivered and marked by
  compare and mark, floor holding it, CLI exit codes 0/1/2/78 and the JSON envelope.
- **Memory:** `tracemalloc` peak at 1 day and 14 days (section 11).
- **Mutation arms** (`mutation_arm.py`): the `>` of the threshold, clause 2, each coverage branch,
  the mask condition (`alerted or due_at`, `cleared_at`), the site-scope exclusion, the routing guard,
  the cell precedence, the event cap. Each must turn a test red.
- `make test` green before any push.

## 16. The owner's decisions on the open questions (2026-12-17)

1. **wifi-link's end rule:** clause 2 stays with 10 minutes: ten good minutes in a row end the
   finding, so the masked unreachable alert follows within about ten minutes of the Wi-Fi coming
   back.
2. **A switched-off Wi-Fi speaker** (section 13, point 1) is reported as `wifi-link`, with the fix
   naming power too; no second condition.
3. **The ssh settings move** to `[watchdog.ssh]`; the old keys `repair.clock.ssh_user` and
   `ssh_binary` are refused at load with a message naming the new place.
4. **Sleeping speaker check** (section 13, point 3) was run before the plan, on the home site's
   samples of two weeks (64,254 rows, one per speaker and minute). Two of the three Wi-Fi speakers
   lost 0 and 1 ssh logins in that time; the third lost 97, 93 of them with port 8090 down too, its
   worst hour (37) a real outage. Two speakers were in standby at the time of the check and every
   sample of their last hour had a working ssh login. Sleep does not cost the ssh login, so
   `wifi-link` does not fire on a sleeping speaker and `thresholds.wifi_link` stays 20.
5. **The report's delivery record** (section 13, point 5) is one new field in `state.json`, written
   in the same atomic write as the rest.

## 17. Amendment of 2026-12-24: signal graphs, channel graphs, access point names

The owner asked for graphs in the report mail and approved their look on a mock-up drawn from real
samples. Where this section and section 9.3 differ for the HTML mail, this section holds; the plain
text of 9.3 and the command of 9.4 stay, with the additions named here.

### 17.1 What the owner decided

- Graphs of the signal strength per speaker, green to orange to red as it gets weaker; errors marked
  clearly over the time span; an HTML mail that reads well on phone, tablet and desktop.
- Extra graphs for a channel change.
- Access point names from the name service where possible, and by hand in the settings. Both are
  possible at once, and the entry made by hand wins.

### 17.2 The HTML mail

Tables with background colours and inline styles only: no image, SVG, script or web font. Order: a
summary card (one line per speaker), the legend, one card per speaker. The day below is the last one the
report covers, named by its date (9.2). The order, by that day: most
minutes without Wi-Fi first; then most minutes on Wi-Fi without an answer, from 15 on; then a mostly
unknown day (17.5); then most minutes on no network, from 15 on; then no signal reading; then the
weaker signal first. A speaker card holds:

1. Name, badge in words (the first that fits: DROPOUTS, NO ANSWER, one of NO LOGIN, CHECK FAILED and NO
   SAMPLES, NOT ON WI-FI, SIGNAL UNKNOWN, WEAK SIGNAL, OK; 17.5 says when the middle ones hold), the
   day's median signal in dBm with its level in words, the weakest reading, and
   the minutes without Wi-Fi and those without an answer, on the day and in the window. NO ANSWER
   needs 15 minutes in the day, about 1% of it: a healthy speaker misses a few. The figures and the
   summary line name every silent minute from the first on.
2. **The day:** one column per local hour, height and colour from the hour's median signal; under it
   a row of event marks and a row showing the channel and access point of each hour.
3. **The window (default 7 days):** days as rows, hours as cells, coloured by the hour's median signal;
   an error replaces the colour with its own mark; the day's median stands at the end of the row.
4. **Channel and access point:** one lane per link over the whole window, with its share of the whole
   window ("43% of the 7 days") and the count of changes in the heading. A speaker that kept one link
   gets one line of text. The links and their shares come from the whole time on each, never from the
   drawing. A link too short to be drawn is named with the days it was used on; links past the sixth
   lane are named with their share below the lanes. Time that belongs to no link counts for none, in
   the lanes and in the shares: from the first sample without Wi-Fi on a speaker is on no link, until
   a sample names one; samples that do not tell the link (no ssh login, no answer, missing) keep the
   link before them for up to 10 minutes, or one sample interval when that is longer, and a longer
   gap is on none from its start. A line says how much of the window that is, so shares that do not add
   up to 100% are understood; below lanes it also names the reasons, all that speaker had and no other.
5. **What happened:** per day, one line per bad spell (hits at most 10 minutes apart) and one line per
   link change; from three changes on one day, a single line with the count and the links. A change
   of access point on the same channel says so. The caps of 9.3 (8 lines a day, then `+N more`) hold.

The day table of 9.3 stays in the plain text and is not in the HTML mail.

| Level     | Default limit | Colour    |
|-----------|---------------|-----------|
| good      | -65 or better | `#1f8a3b` |
| fair      | -66 to -70    | `#f5c02c` |
| weak      | -71 to -76    | `#ee7420` |
| very weak | -77 or worse  | `#b3202a` |

The limits are config keys, refused at load unless they fall in that order. The four steps were
checked for colour-blind readers; a scale of five steps failed that check. Marks: a cross on black
(white in dark mode) for no Wi-Fi, an exclamation mark on violet for on Wi-Fi without an answer, a
ring on pale green for a speaker that answered on no network (in the legend only when it occurs), two
arrows for a changed link, a question mark on grey for no ssh login, a triangle on pale violet for a
failed check (in the legend only when it occurs), a dash on light grey for no
samples. Colour is never the only carrier: heights, marks and words say the same. Link colours avoid
the signal colours, belong to the link, and are the same for every speaker of one mail.

### 17.3 Signal in the fold

The hourly and daily medians come from a count per whole dBm value, clamped to a fixed range, never
from a list of readings, so section 11's bound stands: the counts have a fixed size per open hour and
day. A lane segment is a run of one link; runs per speaker are capped, and past the cap the lanes are
drawn per hour (the hour's most used link, or none when none is known for most of the hour), so a
speaker that hops every minute cannot grow the page. Beside the runs the fold keeps the seconds on each
link, one number per link told apart (12, and one for the others), and the link of each hour of the
window, so both stay whole when the runs are dropped.

Minutes and expected counts come from the interval each sample was taken at, which the samples tell
themselves: today's setting says nothing about stored days. A gap shorter than the interval in force
proves a shorter one, since all samples sit on the interval's grid. A longer one is taken only when
no two of the next 12 gaps are closer, at least 3 and at least half of them are exactly that long,
and the sample sits on the longer grid; otherwise samples are missing. So the fold holds 13 samples
per speaker, whatever their number. Each sample stands for its interval, or less when the next one
came sooner; the last one before a shorter interval stands until that one's first sample.

The samples from 12 hours before the days (12 gaps at the longest interval, an hour) to 3 hours after
them (3 such gaps) are read too, for the interval alone; the last one before the days also says which
link the first day began on. The first samples there are have no interval before them: they tell their
own when the first 3 gaps or more, and at least half of the 12, are equal. What the samples cannot tell
apart:

- Missing samples read as a longer interval, and go untold: every second round missing (or every
  third, and so on) for the whole look-ahead, or for most of it at the first samples there are. The
  last sample before a change to a longer interval, when it sits on that one's grid too, also when an
  outage lies between: it then hides less than one longer interval.
- A changed interval reads as missing samples: a longer one of which fewer than 3 gaps follow, or most
  of whose samples ahead are missing; the first samples there are, when the interval changes within 6
  gaps of them; two changes within 12 gaps.
- A lone sample is read at today's setting.

After a change to a longer interval nothing is sampled until the first minute on its grid. That wait,
shorter than the interval, is told as time without samples, which it is.

The page for 8 speakers and 7 days must stay under the size at which a mail service cuts a message;
the plan names that size with its source and a test holds the worst case under it.

### 17.4 Names for the access points

A sample names the access point by its radio address (BSSID). The name shown is the first of:

1. the entry for that radio address in `[watchdog.wifi.access_points]`;
2. the reverse DNS name, first label only, of the LAN neighbour that owns the radio address;
3. the short form (the last byte of the address).

The owner of a radio address is the neighbour whose LAN address shares its first five bytes, or
all but the local bit of the first, and whose last byte is the nearest at or below it within a small
distance. This rests on how one make numbers its radios (inferred from one site's addresses and
bands, not confirmed at the devices). When two neighbours fit equally, or none fits, the short form
is shown: a missing name is better than a wrong one. `access_point_dns = false` switches step 2 off.

The radios counted as one past the twelfth have no address to look up, and nothing is looked up when
every other one is named by hand.

Neighbours come from the host's own neighbour table. When a radio address finds no owner there, the
report sends one small datagram to each address of the host's own subnet, at most a /24, so the
kernel learns the neighbours, and reads the table once more; at most once per report. The lookup is
bounded in time as a whole, runs outside any lock, and its failure leaves the short form and never
delays or stops a report. A DNS name is untrusted text: control characters are refused, the length
is capped, and the renderers escape it.

### 17.5 What is not known, and a speaker on no network

- **Unknown time** is time with samples whose ssh login failed, time with samples whose check failed,
  and time without samples. A day is mostly unknown when that is more than half of it. Its badge is
  NO LOGIN, CHECK FAILED or NO SAMPLES, whichever took most, and "mostly unknown" with the figures
  stands in place of the signal level; dropouts and NO ANSWER win over it. A day sampling began in
  the middle of counts its earlier hours as without samples.
- **A failed check** is an `unusable` sample. The store does not say whether ssh got in: a failing `iw`
  on the speaker, no ssh program on this host and an answer over the cap look alike. So the report
  says that the check failed and quotes the error, and never speaks of a login.
- **A day with up to half of it unknown** names those minutes in the subject, the headline and the text,
  from the 15 of the next point on, and keeps the badge of its known rest on the page.
- **From 15 unknown minutes in the day on** (about 1% of it; an update or one slow round costs a
  healthy site a few) the subject and the text line name them per speaker, and the headline their
  sum, failed logins, failed checks and missing samples told apart. In the text line the counts
  before them are of checks and are marked so, since these are minutes.
- "No errors and no change of access point" is said of the days that are not mostly unknown, and the
  others are counted beside it.
- **On no network** is a sample whose login worked and in which the speaker says its radio is not
  connected. It is no dropout and no login fault: it has a mark, a letter, a line under "What
  happened" and its own minutes, and ends the channel at once. NOT ON WI-FI needs 15 minutes in the
  day. Whether port 8090 answered changes nothing in it.
- **A login that worked and named no signal** counts as known time. A day without any signal reading
  that has none of the troubles above is SIGNAL UNKNOWN. The words beside the badge of a day without
  a signal reading follow the badge: "not on Wi-Fi" beside NOT ON WI-FI; else "no Wi-Fi", "not on
  Wi-Fi" or "signal unknown", by what took most of the known time.
