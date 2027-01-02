# Changelog

All notable changes to this project will be documented in this file following
the [Keep a Changelog](https://keepachangelog.com/) format.


## [Unreleased]

## [0.13.1] - 2027-01-02

### Added

- The Claude Code skill now covers the whole life of an installation: installing uv, what has to be on
  the host, updating by hand and every day, going back, and uninstalling. It has every mail setting in
  one place, a checklist for "no mail arrives", and says how the watchdog fits with SoundTouch Zone
  Master. It is split into a short page and five reference pages, so a question loads a third of the
  text it did.
- INSTALL.md: how to update a systemd service, go back to an earlier release, and uninstall it.

## [0.13.0] - 2027-01-01

### Added
- `docs/mail-previews.md` shows pictures of the mails, also on a phone and in dark mode.

### Changed
- **A speaker stuck in setup is freed within minutes, not after two passes.** While the `wedged` repair is on, `serve`
  looks at every speaker once a minute between its passes and presses POWER on one that was stuck for 3 minutes without
  a break. It used to wait for the confirmed alert, up to two site passes and the confirm hold. A quick repair raises no
  alert; every other check before a press stays as it was, and after a press nobody could judge yet, no other speaker
  is pressed. New settings in `[watchdog.repair.wedged]`:
  `look_every_s` (60) and `press_after_s` (180). If you put a speaker into setup on purpose, for pairing, POWER ends
  that after `press_after_s`: raise it, or switch the repair off meanwhile.
  A speaker that comes back from an outage is looked at within a minute, too.
- The README is short now: what the watchdog is for, one quick start, and links. What it checks, alerts and repairs
  is in `docs/alerts.md`, the commands, options and exit codes are in `docs/usage.md`, the Python API is in
  `docs/library.md`, and setting up mail is in CONFIG.md. INSTALL.md describes the installation with uv only.
- ssh calls to a speaker no longer pass `PubkeyAcceptedAlgorithms`: the login works without it on SoundTouch 20, 30 and
  Lifestyle speakers. `HostKeyAlgorithms=+ssh-rsa` stays, since they refuse the connection without it.

## [0.12.1] - 2026-12-27

### Fixed
- **An ssh that fails on the watchdog's own host is no longer counted as a Wi-Fi dropout.** Without a passwd entry
  for the service's user, or with an ssh too old for one of the options it is given, every check read as a
  dropout and could raise `wifi-link` alerts for healthy speakers. It is a failed check now.
- `settings list`, `settings set` and `settings reset` work while the resolver cannot answer for the name in
  `repair.speaker_service_url`. They ended with exit code 75, although they never contact that host.
- A speaker you removed and accepted no longer raises a new `wifi-link` alert while AfterTouch is down.
- A speaker that AfterTouch lists only by its address and that does not answer is one `unreachable` alert instead
  of two, and its `wifi-link` alert holds that one back. An alert already open under the address
  stays until the speaker answers.
- A status socket that could not be opened at the start is tried again after every pass, so it opens without a
  restart once nothing is in its way. The log warns once for each reason in a row and says when it opened.
- While another process holds the state lock, a pass that takes up a changed setting waits for it once instead of
  twice before it is reported as failed, and a stop ends that wait. What the setting alters in the state is
  recorded by a later pass instead of never.
- The status socket logs the same fault of a command at most once an hour. A page that asked for a damaged and a
  sound speaker in turn wrote a warning at every round.
- A damaged text in the samples database is reported as damage with the column's name, without printing the text.
  A damaged radio address is not shown as an access point.
- When the look-up of access point names could not start, the next question tries again instead of showing the
  radio address for up to an hour.

### Changed
- The foot of a mail also says that `soundtouch-watchdog settings list` shows levels changed without a file, and
  that they win over the file.
- The manuals and the skill say that Wi-Fi sampling needs ssh, which the Docker Compose image does not have, and
  name the limits and exit codes of `wifi report`.

## [0.12.0] - 2026-12-27

### Added
- **A speaker whose Wi-Fi keeps dropping is alerted as `wifi-link`**, with how many of the last hour's checks
  failed and the access point it was on. It needs Wi-Fi sampling (`[watchdog.wifi] enabled`, off by
  default). More than `[watchdog.thresholds] wifi_link` lost minutes of the last hour raise it (20), and
  `[watchdog.wifi] link_back_minutes` good minutes in a row end it (10), or an hour that lost no more than
  `wifi_link` minutes. Set either key after the update:
  0.11.1 refuses a configuration with one of them.
- The status socket's fault kinds have the new word `wifi_link`.

### Changed
- While a speaker's `wifi-link` alert stands and its link is still bad, its `unreachable` alert waits, so one
  bad link is one alert. It no longer waits once the link is good again, or once there are too few samples to
  judge it. It never waits when a notifier mutes `wifi-link` but not `unreachable`.

### Notes
- Going back to 0.11.1 or older after a `wifi-link` finding: that version cannot read the state file, sets
  it aside and starts with an empty state.

## [0.11.1] - 2026-12-27

### Fixed
- **Stopping `serve` no longer waits for the next check when Wi-Fi sampling is on.** The part that measures the
  Wi-Fi could take the stop signal from the main loop, so a stop, a restart or an update sometimes hung for
  minutes. No check, alert or stored value was lost.

## [0.11.0] - 2026-12-27

### Added
- **Every message can be sent in German, Spanish, French, Italian or Russian:** `[watchdog.messages] language`
  (`"en"` by default, `"de"`, `"es"`, `"fr"`, `"it"`, `"ru"`), one setting for email and ntfy. Another word is
  refused at the start. It can also be changed while `serve` runs, as `messages.language`. Set it after the
  update: 0.10.0 refuses a configuration with that key. What the watchdog logs, stores, answers on the
  status socket and prints on the command line stays English. A text without a translation is sent in
  English, and the log says how many there were. The Spanish, French, Italian and Russian texts were written and
  checked by a language model; no native speaker has read them yet, so corrections are welcome.
- `mail-preview --language` writes the sample mails in a language without setting it. Without the option it uses
  the one that is set, and so does `test-alert`: the configured one, or the one it was changed to while `serve` runs.
- The status socket's `settings` answer has a value of the new type `language`.

### Fixed
- The alert that a repair switched itself off names the whole command that switches it on again: a long reason
  could cut the command off.

## [0.10.0] - 2026-12-26

### Added
- The level of each message, the muted alert kinds and the time of the Wi-Fi report can be changed while
  `serve` runs, without editing a file: by a program on the status socket (`settings`, `set_setting`,
  `reset_setting` in `docs/protocol.md`) or with `soundtouch-watchdog settings list`, `set` and `reset`. A change
  is kept in `settings.json` beside the state file, holds from the next pass and wins over the configuration
  until it is reset.
- `[watchdog.api] change_settings` (on): with `false` a caller on the socket sees these settings and cannot
  change them.
- The status names what nobody is told (alerts, failing passes or damaged data set to `"never"` everywhere) and
  the repairs that pause because no notifier has both the alerts and the repair reports.
- `self-check` lists the changed settings; with `--json` as `changed_settings`.
- A damaged `settings.json` is moved aside and the owner is told where `corrupt_state` is on; until then the
  status has `settings_replaced_at` and `self-check --json` has `settings_corrupt_notice`.

### Changed
- **Whoever may ask on the status socket may now also change these settings,** `"never"` for the alerts
  included: with `[watchdog.api] group` set, every user in that group. The socket of 0.9.0 only answered. To
  keep it so, set `[watchdog.api] change_settings = false`, and set it after the update: 0.9.0 refuses a
  configuration with that key.
- `self-check` judges what `serve` runs on, the configuration with the stored changes. What only a change
  causes, a repair that pauses or every message at `"never"`, is shown and is no problem.
- `repair` refuses, with exit code 78, a preset repair that a stored change pauses.

## [0.9.0] - 2026-12-26

### Added
- `serve` answers other programs on its host over a Unix socket: how the site stands, each speaker's Wi-Fi link
  now, and its history over the last day, week or month. A page such as soundtouch-zonemaster's can show them.
  It only answers; nothing asked there reaches a speaker. The protocol is in `docs/protocol.md`, with recorded
  exchanges in `docs/examples/status-socket`.
- `[watchdog.api]`: `enabled` (on), `socket_path`, `group`, `max_connections` and `request_timeout_s`. By
  default the socket is `/run/soundtouch-watchdog/api.sock` and only root and the service's own user may ask.
- `self-check` says where the status socket is configured to be; with `--json` as `status_socket`.

### Changed
- `[watchdog.wifi] retention_days` is 35 by default instead of 14, so a page can show a month. A value you set
  stays. 35 days take about 6 MB of disk per speaker at one sample a minute.
- The unit `install-service` writes has a `RuntimeDirectory`. An installed service has no status socket until
  `sudo soundtouch-watchdog install-service` ran again.

### Fixed
- A very long name a speaker reports does not hold up a pass: the search for URLs in it takes time in line
  with its length.

## [0.8.0] - 2026-12-26

### Added
- `[watchdog.wifi] report_unknown_minutes` (120, from 15 to 720): from how many unknown minutes on a day
  does not count as `OK` in the daily Wi-Fi report. Unknown are the minutes whose ssh login or check failed
  and those without a sample.

### Changed
- A day with two unknown hours or more is not `OK`: its badge is `NO LOGIN`, `CHECK FAILED` or `NO SAMPLES`,
  unless a dropout, no answer or no network wins over it, and with `wifi_report` at `"on_error"` the report is
  sent. Until now that took more than half of the day, so a day with eleven blind hours passed as `OK` and
  nobody was told. The signal of the known hours stays in the report.
- The mail names a day's unknown minutes from 15 on, as its subject does, and only the kinds that day had; an
  earlier day known only in part is named with its unknown time. `wifi report --json` has `too_unknown` per day.

## [0.7.0] - 2026-12-25

### Added
- Each message of `[watchdog.messages.email]` and `[watchdog.messages.ntfy]` has three levels: `"always"`,
  `"on_error"` (only when it tells of something wrong) and `"never"`. `true` and `false` still work and mean
  `"always"` and `"never"`, in every spelling a switch took before (`1`, `0`, `on`, `off`, `yes`, `no`).
- `[watchdog.messages] start_outage_s` (3600): with `start` at `"on_error"`, how long no pass must have
  completed before a start is reported. Where `stale_after_site_intervals` times `site_pass_s` is longer,
  that time counts instead.
- `[watchdog.messages] updates`: the level a script of your own that updates the watchdog can read with
  `config`, for its mail about the result.

### Changed
- **Existing installs send fewer messages.** The default of every message is now `"on_error"`: no start message
  on the very first start or after a stop of an hour or less, no summary of the first pass, no report of a
  repair that worked, and no daily Wi-Fi report when nothing was wrong. When a repair worked, the fault's own alert is not sent
  either, so only the log tells of both. Alerts, recoveries, reports of failed repairs and of dry runs, and the
  watchdog's own trouble are sent as before. To get everything, set the keys to `"always"`. A key set to `true` or
  `false` in your configuration keeps its meaning.
- With fewer messages, a mail account or ntfy topic that stopped working is by default noticed only when a
  message is due. `soundtouch-watchdog test-alert` checks it at any time.
- A start message says that the time the watchdog was not running is not known when the host's clock is
  behind the last completed pass. It named a time that ended before it began.
- The mail's footer names the keys to set to `"never"`.

## [0.6.0] - 2026-12-25

### Added
- When the daily Wi-Fi report still cannot be made an hour after the first try (its samples are locked
  or damaged, or reading them takes too long), a short message says so, with the reason, once for that
  day's report, to the notifiers that get the report. Until now only the log said it.
- `wifi report --json` gives each speaker's `not_measured_since`: the time of its last sample when it is
  no longer measured, else `null`.

### Changed
- In the Wi-Fi report a speaker that is no longer measured (put on the network cable, excluded or taken
  off AfterTouch's device list) comes after all others, with the badge `NOT MEASURED` and since when, and is left out of the
  subject. It was shown as `NO SAMPLES`, first of all speakers, until its last sample left the report.

## [0.5.1] - 2026-12-25

### Fixed
- With several mail recipients of which the mail server refused one, the others got the same alert
  again with every pass, without end where an address was wrong. A message now counts as delivered
  once at least one recipient has it, as the Wi-Fi report already did. The log warns and names the
  missing recipient by its place in `[email] recipients`; it gets the alert with its next reminder at the
  earliest, and no `notifier-failing` alert is raised for it. `test-alert` still reports such a send
  as failed (exit 1), now with that place.

## [0.5.0] - 2026-12-24

### Added
- A daily Wi-Fi report while `[watchdog.wifi] enabled` is on: from `report_at` (07:00 in
  `[watchdog.alerts] timezone`) each speaker's signal, dropouts, channels and access points of the last
  `report_days` (7) complete days, as charts in the HTML mail and as letters and a table in the plain
  text, the speakers in most trouble first: no Wi-Fi, then on Wi-Fi without an answer. A day the report
  knows little about, because the ssh login or the check failed or samples are missing, says so and is
  never `OK`, and a speaker that answers while on no Wi-Fi network is told as that. Minutes stay
  right for days sampled at another `sample_interval_s`. Each channel has its share of all the days;
  time without a known channel counts for none.
  `[watchdog.messages.<notifier>] wifi_report` switches it, on for email and off for ntfy. It has its
  own limit, one a day, so it never delays an alert. When a mail server refuses only some recipients,
  the report is not sent to the others again. A notifier that refuses a message with the report is sent
  the rest of it without the report in the same pass, and the report is tried again at most once per
  `[watchdog.alerts] min_interval_s`. While sampling is off nothing is built or sent.
- Access points in the report have the name the network gives their address, or the one you set in
  `[watchdog.wifi.access_points]`, which wins. `access_point_dns = false` switches the look-up off.
- `soundtouch-watchdog wifi report [--days N | --since DATE] [--json]` prints the report of any stored
  days. In the JSON a key that counts samples ends in `_samples`.
- `mail-preview` shows the Wi-Fi report: a usual week, the worst one with every state an
  hour can have, and one below alerts.

### Changed
- With Wi-Fi sampling on, a configuration that loaded before is refused (exit 78) in two cases:
  `retention_days` of 7 or less while `report_days` is not set below it, and passes so close together
  that the 30 seconds a report may take no longer fit between them. The refusal names the keys.
- With Wi-Fi sampling on, the longest stop of `serve` is 30 s longer (411 s at the defaults). Run
  `install-service` again, which sets `TimeoutStopSec=471`, or raise `stop_grace_period` in a Compose
  file to 471 s.
- Once a day of the report is settled, the state file has a key (`wifi_reported_day`) 0.4.6 does not
  know: a rollback then sets the file aside and starts with an empty state, so every last-known-good,
  repair window and latch is forgotten. Without sampling the key is never written.

### Fixed
- The Quickstart notebook ran into an assertion since 0.4.6: it expected exit code 1 of a command that
  fails, which is 2 now.

## [0.4.6] - 2026-12-24

### Changed
- INSTALL.md and the skill say what Docker Desktop for Windows does with the Docker Compose route: it
  works while a user is signed in, stops at sign-out, and does not start by itself unless told to.

### Fixed
- A host clock that is behind for a pass and then set right (a host that starts before its time is
  set) no longer ends the `window_s` of an account repair, a store or a POWER press early, nor the
  quiet period and the confirm hold of a button that was just lost: a second repair or press could
  come up to the whole window too soon. After a clock that ran ahead is corrected, each still waits
  one window from the first pass after the correction, one pass more at most. While a repair, a
  press, an account's view or a lost button in it is dated later than the host's clock, and for a
  repair or a press until it is `window_s` old, that entry of the state file has a key (`ahead`)
  0.4.5 does not know there: a rollback then sets the file aside and starts with an empty state, so
  every last-known-good, repair window and latch is forgotten. A state file without the key loads in
  0.4.5.
- A host clock that is set while an alert waits out `alerts.confirm_hold_s` no longer ends that wait
  early: `serve` measures the wait in the time that passed. A fault found while the clock was behind
  was confirmed as soon as the clock was set right, and a first repair or POWER press could come
  with it. A wait that began before a restart of `serve` is still taken as the state file has it.
  The state file does not change.
- An unexpected error (a defect in the program) ends with exit code 2, "could not run", instead of 1. 1 means
  "findings" or "no" here, so a script reading only the exit code took a crash for a result.

## [0.4.5] - 2026-12-22

### Fixed
- After a host clock that ran ahead is corrected, a clock repair made meanwhile holds its speaker for
  `window_s` from the first pass after the correction (one pass more at most), not for the whole time
  the clock had been ahead as well. While such a record counts, the state file has a key (`ahead`)
  0.4.4 does not know: a rollback then sets the file aside and starts with an empty state, so every
  last-known-good is forgotten.
- Control characters are taken out of every log message and field, and a run of line breaks or tabs
  becomes one space, so text from a speaker or a server cannot forge or colour a log line; a field
  whose name ends in `_traceback` keeps its line breaks.
- A configured secret is masked in the log when it is escaped as in JSON, percent-encoded in lower
  case, or split by a control character or a line break, too; so is the heartbeat URL as the HTTP
  client sends it, with only the characters encoded that must be, and a secret in the arguments of a
  log message that cannot be formatted.
- The `Error:` line `serve` prints when its start message reached no notifier, or when its state file
  or lock is refused, masks the configured secrets: under systemd it goes to the journal.
- A log field that holds more than 10000 values is logged as `***` instead of being searched for
  secrets without a bound.
- The preset repair report, the note on a wedged speaker, the refusal of a preset repair inside the
  alert cooldown and `repair` round the time before which nothing happens up to the whole minute, so
  it is never named too early.
- The `Fix:` line of a clock repair report is cut at 2000 bytes: a longer one pushed itself and
  every line after it out of an ntfy message.
- `[watchdog.repair] enabled = true` with an empty `kinds` is refused with one message, without the
  second one that asked for a `speaker_service_url` because of an `account-short` nobody listed.
- `config-generate-examples --help` no longer promises every setting: the files are generic and hold
  none of this tool's.
- The skill's steps for a deleted station that comes back hold every repair as a dry run, since a live
  `short` repair could store the button back.
- Both install routes run `check` before the first `serve`, and link uv's install page instead of
  piping its installer into a shell. README.md lists every command, and CONFIG.md says what `serve`
  does with a state file it cannot read and what budget the wedge repair needs beside a dry-run clock
  repair.

## [0.4.4] - 2026-12-22

### Added
- The repository is a Claude Code plugin with one skill, `soundtouch-watchdog`, on installing,
  configuring and running the watchdog: `/plugin marketplace add bitranox/soundtouch-watchdog`,
  then `/plugin install soundtouch-watchdog`.

### Fixed
- A configured secret (`[email] smtp_password`, `[watchdog.admin] password`,
  `[watchdog.heartbeat] secret_url`, `[watchdog.ntfy] token`) is replaced by `***` in log messages
  and their fields. Only URLs were cut to the host before, so a password a library put into its
  exception message reached the console, the journal and the ring buffer. Not masked: the
  name of a log field, a secret under 4 characters, in base64, escaped as in JSON or cut short, one
  given as `send-email --smtp-password`, one only the profile of `config --profile` sets (it is
  loaded after logging started), a field that is neither text nor a list or table of text, a
  traceback logged as `exc_info`, and a field bound to the log context.
- A clock-only repair (`[watchdog.repair] kinds` without `account-short`) no longer resolves a
  `speaker_service_url` left set: only the account repair reads it, so a start no longer waits on
  DNS for it or exits 75 while the resolver is down.
- A dry-run clock repair whose `repair_budget_s` is no longer than one clock read
  (`timeouts.speaker_budget_s`) is refused (exit 78), naming the figure it needs: the step's budget
  starts before its first re-read, so such a dry run never recorded what it would do.
- A clock repair report for a clock that held says the next attempt comes only if the clock is
  reset again; it used to read as if another attempt were planned. The `clock-reset` fix text names
  every switch the clock repair needs (`enabled`, `clock-reset` in `kinds`, no `dry_run`).
- A clock repair report shows the next attempt rounded up to the whole minute, never a minute
  before the window ends; a clock that read the watchdog's time says "the same as the watchdog's
  time" instead of "0 s ahead of the watchdog's time"; and its `Fix:` line keeps a long
  `ssh-keygen` command whole instead of cutting it at 300 characters.
- The clock repair logs why it leaves a speaker alone (its window, an owed report, a clock already
  right on the re-read), asks the setter for its time sources before it writes its record, and a
  setter with no source leaves no record. A record dated after this host's time says by how much
  (its clock went back) instead of "-90 s ago".
- A speaker that left the site keeps its clock repair record only while a report is owed or
  `window_s` runs, counted from the attempt or, for `not-connected`, from the last one reported;
  the record used to stay in the state file for good.
- A time source named twice in different case is tried once.
- The help of `repair`, `repair-reset` and `release-speaker` lists exit 75, which they could already
  return. INSTALL.md no longer says that `sudo accept` leaves root-owned files: it exits 78 and
  changes nothing, while a `serve` started by hand as root does leave them.

### Changed
- No command the watchdog starts (such as `ssh`, `ssh-keygen` or `systemctl`) sees its own
  `SOUNDTOUCH_WATCHDOG___*` variables any more, the SMTP password and the ntfy token among them.
- `[watchdog.repair] enabled = true` with an empty `kinds` is refused (exit 78): such a repair
  repairs nothing.
- `[watchdog.ssh] binary` written as a relative path (such as `bin/ssh`) is refused (exit 78):
  `self-check` would judge it from the directory it runs in, `serve` under systemd from `/`. A
  program name found on `PATH` or an absolute path is taken as before.

### Removed
- The template's `rename.sh`, `rename_dry.sh` and `reset_git_history.sh` from the repository root.

## [0.4.3] - 2026-12-22

### Fixed
- `config --profile <name>` refuses a `[lib_log_rich]` setting that lib_log_rich refuses, as
  `config` without a profile does: exit 78 and one `Error:` line naming each refused key. It used
  to print the profile's configuration anyway, with only a warning when the setting also applied
  without the profile, and with no word at all when the setting was in the profile's own files.
- `watchdog.ntfy.server` refuses a URL with a backslash, naming the backslash. The HTTP client
  reads `\` as `/` while the configuration display reads it as text, so the two disagreed on the
  host: `https://ntfy.example\base` was accepted, and `http://ntfy.example\@other.example` was
  refused as carrying credentials, which it does not.
- `accept` (and every other command that reads the state file without creating it) refuses a state
  file this user owns but whose mode forbids reading it with exit 78, naming the file, as
  `self-check` does, before it reads the speakers. It used to exit 2 with a raw permission error.
- The help of `check`, `accept`, `test-alert`, `mail-preview`, `install-service` and `serve`, and
  README.md and INSTALL.md, say what exit 75 promises: nothing the command checks before it runs
  is wrong, and it did not run. They used to say "nothing else is wrong", though a problem only
  the run finds (a service that does not answer, a corrupt state file) waits for the retry.

### Changed
- The unit `install-service` writes orders `serve` after `postfix.service` and `exim4.service`
  (ordering only; a mail server that is not installed is ignored). After a boot the start message
  used to reach a local mail server before it listened now and then: `serve` exited 75 and
  systemd started it again a minute later. A site gets the new unit when `install-service` runs.

### Added
- README.md and INSTALL.md show how to install with a seven-day supply-chain cooldown that still
  takes this tool's and its own libraries' newest releases.
- README.md lists every exit code the commands use; CONFIG.md documents the `[email]` section's
  keys, types and defaults and how the section is read.

## [0.4.2] - 2026-12-21

### Fixed
- The Quickstart notebook fails when one of its shell commands fails. An IPython `!` line never
  raises, so the notebook passed whatever its commands returned; every `!` line is now followed by
  an assert on its exit code (0, or 1 for the cells that show `fail`).
- The Quickstart notebook no longer runs `soundtouch_watchdog hello`, a command this CLI does not
  have.
- The Quickstart notebook installs the checkout it runs in, so CI's notebook job tests the commit
  under test rather than the code already on GitHub's default branch. Outside a checkout it still
  installs from GitHub. The installs run as argument lists, so a checkout path containing a space
  reaches uv as one argument.
- `release-speaker` accepts the device id in any case, as `repair --speaker` does: a held speaker
  named in lower case is released. It used to answer "not held" and list the same speaker as held.
- A wedge repair report that goes out only after `release-speaker` released its speaker (no
  notifier had taken it yet, say while mail delivery failed) says the speaker was released. It
  used to say the watchdog will not press it again and to ask for the restart and the
  `release-speaker` run already done.
- A speaker that answers `/now_playing` without naming a source after a POWER press is read as
  not answering, as the configuration documents ("nothing named"). It used to count as playing
  a source of its own, which ended the press `woke`, turned the repairs off until `repair-reset`
  and sent an urgent report.
- The POWER-press repair's reads ask a speaker only for `/info` and `/now_playing`, what they
  decide on. A failed request for its presets, sources or clock no longer ends the repair
  "cleared" with a note in the speaker's `wedged` alert saying it did not read wedged, which
  also held the speaker back from a press for one `back_off_s`.

## [0.4.1] - 2026-12-21

### Fixed
- An alert that falls due within an hour of a restart is mailed at once. The start message has an
  hourly limit of its own per notifier (`[watchdog.alerts] min_interval_s`), apart from the limit
  every other message shares, so a deploy or `install-service` no longer holds back the next
  alert. A service manager restarting serve every minute still sends at most one start message an
  hour; a start message held back is named in the notifier's next message, or in a note of its own
  once the start limit allows one. A start message carrying only a corrupt notice counts against
  the start limit too. The state file keeps the start limit under `start_floors`, written only
  while a notifier has one. See CONFIG.md, "The hourly floor".

### Rollback
- A state file holding a `start_floors` key is read by 0.4.0 and earlier as corrupt (copied to
  `<state file>.corrupt-<epoch>` and replaced with a fresh state, with the losses the 0.3.0
  rollback note lists). The key is written from the first start message a notifier is sent or
  held and then stays, so a state file this release has started on holds it, also after an
  `install-service` whose start ran before its check failed. Before rolling back, stop serve and
  remove the `start_floors` key from the state file.

## [0.4.0] - 2026-12-20

### Added
- Two findings about the service's BMX registry, the base URLs a speaker fetches internet radio
  and TuneIn from. Each is its own kind, with its own key, threshold and fix, beside
  `registry-foreign`; neither is a `self-check` problem, so neither can fail `install-service`.
  - `registry-entry-missing`: the registry lacks `LOCAL_INTERNET_RADIO` or `TUNEIN` (an empty list
    lacks both); the alert names which. Its own kind rather than part of `registry-foreign`: the
    fix differs (an absent entry is not a wrong `server_url`), and absence is judged on every pass
    that read the registry, where `registry-foreign` is held while no speaker answers. A pass that
    could not read the registry holds it. Threshold `[watchdog.thresholds] registry_entry_missing`,
    2 by default like `registry_foreign`, over the same registry body.
  - `registry-unreadable`: the service answers, but its registry cannot be fetched or parsed (a
    404, an error status, a body that is not the registry, a JSON object without `bmx_services`
    among them; a present empty list is `registry-entry-missing`); the alert names why. Before,
    this was only logged as "registry unreadable, not judged" and nothing alerted. Threshold
    `[watchdog.thresholds] registry_unreadable`, 3 by default like `service_down`, so the one
    unreadable reading after a nightly restart does not alert. A pass with the service down does
    not ask for the registry: `service-down` speaks for it alone, and the registry streak neither
    grows nor clears there, so one outage sends one alert.
- `check` reports both kinds like every other finding, so an unreadable or incomplete registry
  now exits 1 (findings) where it exited 0 before; its `--json` `service.registry` stays `null`
  for an unreadable registry.
- CONFIG.md describes the three registry findings and the limit none of them covers: an entry on a
  Bose cloud host is never judged (it is what AfterTouch's DNS mode advertises), so one advertised
  while DNS mode is off raises no finding.
- **`[watchdog.wifi]`**, shipped in `68-watchdog-reachability.toml` and off by default
  (`enabled = false`): the settings of the Wi-Fi sampler, `exclude`, `sample_interval_s`,
  `tcp_timeout_s`, `ssh_timeout_s`, `max_parallel` and `retention_days`. They are checked whether
  or not sampling is on, and refused (exit 78): a `sample_interval_s` that does not divide 3600;
  `tcp_timeout_s` plus `ssh_timeout_s` not shorter than `sample_interval_s`; while sampling is on,
  that sum above `[watchdog.intervals] pass_deadline_s`; and an `exclude` entry that is blank or
  holds a control character or an invisible formatting character, named by its position. An
  `exclude` entry names a speaker by its name, as written, or by its device id, in either case.
- While sampling is on, `self-check` looks up the ssh program as it does while the clock repair is
  live, and its `ssh-missing` problem names what needs ssh: the clock repair, Wi-Fi sampling, or
  both. Its JSON is unchanged. A state directory ssh would misread is refused while sampling is
  on too, naming the sampler.
- While the clock repair is live or sampling is on, `self-check` also looks up the `ssh-keygen`
  that goes with the ssh program (beside `[watchdog.ssh] binary` when that is a path). While
  sampling is on, an ssh found without it is an `ssh-missing` problem naming `ssh-keygen`: without
  it every ssh call is a first contact and runs alone, so the sampler reaches the speakers one at
  a time. While sampling is off it is only a warning in the log, never a problem: the clock repair
  runs one ssh call at a time anyway, and works without it as before, so a configuration the
  previous release accepted does not fail `install-service` over it.
- While sampling is on, `serve`'s start checks the Wi-Fi sample database (`watchdog.sqlite` in the
  state directory) with SQLite's `quick_check`. A damaged one is moved aside with its `-wal` and
  `-shm` (`watchdog.sqlite.corrupt-<epoch seconds>`, the files keeping their suffix after it) and a
  new one is started. The owner is told through the `corrupt_state` switch, beside a corrupt state
  file and in the database's own words: the start message names the moved file, and every pass's
  message carries the notice until a notifier carrying `corrupt_state` took it; with
  `corrupt_state` off everywhere it is logged as a warning. A database that is only locked is left
  as it is. While the notice waits, `self-check` reports it as `db-corrupt-not-reported` (its JSON
  names the file under `data.state.db_corrupt_notice`), and `install-service` shows that problem
  on its own `never blocks:` line (`data.verification.never_blocking` under `--json`, a list
  present in every envelope) and never fails an install over it, before or after the start: a
  rollback cannot repair the database.
- **Rollback hazard:** while such a notice waits, `state.json` holds a `db_corrupt_notice` key. A
  release before this one refuses every key it does not know, so rolling back to it then sets the
  whole state file aside as corrupt (every speaker's last-known-good is taken anew). The key is
  written only while a notice waits and is removed once a message delivered it.
- While sampling is on, each site pass reads `/networkInfo` from every speaker, inside that
  speaker's read budget, and records which speakers are on Wi-Fi and by which interface (`wlan0`
  to `wlan9` only; another name is left out with a warning giving its length, never the name, once
  a day per speaker). A failed `/networkInfo` never makes a speaker unreachable or changes an alert;
  the speaker keeps what its last good answer recorded. A speaker `exclude` names is not asked for
  `/networkInfo`. A refused write of the set is a warning, never a failed pass, given at most once
  a wall-clock hour per kind of refusal.
  A speaker the service no longer lists, that has not answered for over an hour and that two
  passes in a row missed, leaves the set, so the sampler stops probing a speaker that left the
  site (after about an hour, or two site passes when `site_pass_s` is longer); a speaker answering
  at an address takes it over at once, and the speaker the set held there before leaves the set.
  An address is kept in its canonical form, so an IPv6 address the service lists in upper case is
  the same address as its lower-case spelling; a speaker listed at an address with an IPv6 zone
  (`%`) is left out of the set with a warning naming the speaker, once a day per speaker.
- **Wi-Fi sampling runs in `serve`** while `[watchdog.wifi] enabled = true`: right after the start
  message, a thread of its own probes every Wi-Fi speaker of the set once per `sample_interval_s`,
  on the wall-clock grid, and writes each round into `watchdog.sqlite` in the state directory
  (mode 0600, created by `serve`), keeping `retention_days` of samples. At most `max_parallel`
  probes run at once, each further speaker probed as a probe ends, so a speaker that stalls holds
  back no other. A stop of `serve` waits for at most one round's running probes (one speaker's `tcp_timeout_s + ssh_timeout_s`), inside
  the stop timeout `install-service` already gives the unit. A `watchdog.sqlite` a newer release
  wrote is left untouched: sampling is off until `serve` restarts, one error line names the file and
  both schema versions, and the passes run on. A sampler thread that ends any other way is logged as
  an error and started again at the next site pass. With `enabled = false` nothing samples, and
  `watchdog.sqlite` is neither created nor read.
- A speaker that refuses the sampler's ssh, its connection (no ssh server listening) or its login
  (a key it does not take), is recorded as no login (`refused`), never as a lost minute, and the
  log warns about it once a day per speaker: "ssh refused: enable ssh on it or add it to
  [watchdog.wifi] exclude". A connection that times out, or a speaker that does not answer, is a
  lost minute.
- A whole-number reading of a probe past what `watchdog.sqlite` can hold (a signed 64-bit integer)
  is stored absent; the rest of that sample and the round's other samples are stored as read, and
  the log warns once a day per speaker and reading.

### Changed
- A speaker's first ssh contact runs alone, so no two logins append to `known_hosts` at once. The
  watchdog asks `ssh-keygen -F` (the one beside `[watchdog.ssh] binary` when that is a path)
  whether a speaker is already in the file and remembers a yes while `serve` runs; the wait for
  another speaker's first contact counts against the call's own timeout, and a call that waits it
  out ends as not started, never as a timeout of ssh.
- **`[watchdog.repair.clock] ssh_user` and `ssh_binary` moved to `[watchdog.ssh] user` and
  `binary`**, shipped in the new `68-watchdog-reachability.toml`: one ssh login for everything the
  watchdog runs over ssh. A configuration that still sets either old key is refused (exit 78) with
  a message naming where it went, for example `ssh_user has moved: set user in [watchdog.ssh]
  instead`.
- The clock repair's ssh keeps at most 64 KiB of what ssh prints on stdout and 16 KiB on stderr:
  an ssh that prints more is stopped, and its attempt fails with exit status 125 and the detail
  `output over the cap`. Such an attempt counts as one where ssh got in, like an ntpd that failed:
  it starts the speaker's `[watchdog.repair] window_s` (6 hours by default), so the speaker is not
  tried again until that has passed, where an ssh that could not connect is tried on the next
  pass. The `ip route` lookup of the default gateway is bounded the same way. The cap lives in a
  new runner, `run_bounded`; `run_command`, which `install-service` uses, is unchanged, so its
  `systemctl` output stays uncapped. `run_bounded` reads its pipes unbuffered, so a running
  command holds no read buffer beside its capped output.
- The refusals of `[watchdog.ssh] user`, `ntp_servers` and `fallback_server` name the rule as it
  is checked: letters, digits, `.` and `-`, starting with a letter or digit, at most 253
  characters. Before, these refusals (the user one under its old name `ssh_user`) said only "not
  starting with '-'", though a leading `.` was refused too.
- A clock repair attempt whose ssh got in and whose remote command then exited 124, 126 or 127
  (for example `sh: ntpd: not found`) now keeps the speaker's `[watchdog.repair] window_s` like
  any other failed ntpd. Before, these statuses read as this host's own timeout or a missing or
  unstartable local ssh, so the speaker was tried again on every pass. A local timeout, a local
  ssh that is missing or cannot be started, and ssh's own exit 255 still count as never got in.
- `[watchdog.ssh] binary` is refused (exit 78) when it is empty or holds a control character (NUL
  included): `must name a program: not empty, and without control characters (NUL included)`.
  Before, a NUL in it made the clock repair's ssh call raise an error instead of failing as an
  attempt.
- A speaker address the clock repair would hand to ssh is used only when it is an IP address in
  its canonical form with no IPv6 zone; any other value fails the attempt without starting ssh.

### Fixed
- When the speaker's ssh host key changed, the clock repair's `Fix:` line names the `ssh-keygen`
  the watchdog itself runs: the one beside `[watchdog.ssh] binary` when that is a path. It named
  `ssh-keygen` from `PATH`, which may be another installation's or missing.
- A 401 on a request the watchdog sends without credentials (the device list, the BMX registry)
  is reported as `HTTP 401, refused to a request sent without credentials`. It said the admin area
  needs credentials (`watchdog.admin`), but those requests never carry them, so setting it changed
  nothing.
- CONFIG.md and the shipped `66-watchdog-repair.toml` now state what `wedged` beside an account
  repair needs with `short` listed too: at the default timeouts `repair_budget_s` at least 383 s
  (`intervals.pass_deadline_s` at least 579 s, `intervals.site_pass_s` at least 650 s), and with
  the clock repair live too 478 s (674 s, 745 s). They gave only the figures without `short`
  (375 s, 470 s with the clock repair live), which the load refuses and `serve` warns below once
  `short` is listed, since a store of every button takes longer than six adopts.
- `config` (both formats, with `--section` and with `--set`) shows the values of
  `[watchdog.intervals] site_pass_s`, `station_pass_s` and `pass_deadline_s`, of `[watchdog.messages]
  email.first_pass_summary` and `ntfy.first_pass_summary`, of `[lib_log_rich.payload_limits]
  extra_max_keys` and `context_max_keys`, and of the shipped `[lib_log_rich.scrub_patterns]`.
  Before, it printed `***REDACTED***` for each, because the configuration library masks every key
  whose name holds a secret-looking word such as `pass` or `_key`. The secrets stay masked:
  `[email] smtp_password`, `[watchdog.admin] password`, `[watchdog.ntfy] token` and
  `[watchdog.heartbeat] secret_url`. Log events were not affected.

### Rollback
- A state file holding a `registry-entry-missing` or `registry-unreadable` key is read by an
  earlier release as corrupt (copied to `<state file>.corrupt-<epoch>` and replaced with a fresh
  state, with the losses the 0.3.0 rollback note lists). A key stays while its fault stands and,
  once it alerted, until the cooldown of its last alert (`cooldown_s`, 6 hours by default) is over
  after its recovery went out; one that never alerted is dropped on the first pass that reads the
  registry clean. Roll back once the registry reads clean again and the recovery of any such
  alert went out more than `cooldown_s` ago.

## [0.3.2] - 2026-12-18

### Fixed
- `install-service` no longer fails an install on two problems that stood before it: a notifier
  that keeps failing (`notifier-failing` about the same notifier), and a corrupt state file no
  message has reported yet (`corrupt-not-reported` about the same file).
  When the check before the start reported one and the check after a pass since the start
  reports it again, it is shown on a `stood before:` line and as
  `data.verification.stood_before` under `--json`, and the install is verified (exit 0) when
  nothing else is wrong. Before, such a condition failed every install while it lasted, so an
  updater that rolls back a failing install rolled back every release. A release that breaks a
  notifier already failing before the install is now verified too: both versions fail to deliver
  through it. Where a failing notifier carries the start message (its `start` switch, on by
  default) and no notifier delivers, `serve` cannot run at all (its start message reaches no
  notifier), so `install-service` still fails there, on every release. Where every notifier has
  `start = false`, `serve` sends no start message and runs, so a lone notifier, or every
  notifier, failing before the install and still failing stands before too: the install is
  verified (exit 0) though no notifier delivers. Every other problem still fails
  the install: a notifier failing since the start, another corrupt file, a streak of failing
  passes, a stale last pass, a `notifier-failing` from a `self-check` too old to name its
  notifier, and anything on a first install. `--wait` still waits for a pass since the start;
  only the judging after it changed.

### Added
- `self-check --json` names the notifier of a `notifier-failing` problem in the problem's
  `notifier` key; no other problem carries the key, and every other problem prints as before.

## [0.3.1] - 2026-12-17

### Added
- `self-check` shows the short repair's presence history while `short` is listed, on a
  `short presence` and a `peer restore` line and as `data.state.short_presence` under `--json`
  (`kept`, `speakers`, `seen_holding`, `restorable`, `not_restorable`, `answering`,
  `answering_since`, `last_held_at`): how many speakers some pass saw holding a button, the latest
  pass that did, since when every answering speaker has answered, and for how many speakers a
  button lost from the speaker and its copy could be restored from the other speakers now, with
  the condition each of the others fails (`no-peer`, `never-held`, `set-differed`,
  `peer-missed-pass`). It is information only: no state of it makes `self-check` exit non-zero or
  `install-service` fail. Without `short` listed the text and the JSON are unchanged.

## [0.3.0] - 2026-12-17

### Added
- The `short` repair: with `short` listed beside `account-short` in `[watchdog.repair] kinds` and
  repair enabled, the account step may store a button a speaker lost back on the speaker itself
  (`POST /storePreset`), after any `account-short` repair and only for a confirmed `short` alert:
  from the speaker's own row in the account's copy, or, when the copy lost the row too, from the
  other speakers' rows, only if each of them holds the button with the same station, answered on
  every pass since this speaker last held it, and held the same set of buttons then. Every other
  case is refused and alerted with its fix line. Stores go 1.5 s apart after a re-read that refuses
  a button lost meanwhile; the next regular pass judges the store, which holds the speaker's
  `short` alert until then and latches the preset repair off when it spread or did not hold;
  another speaker that lacked the button before the store and still lacks it after is no verdict
  on the store (whether the account's share passes a stored preset on to it is not known) and
  stays `short` for a later pass of its own. It
  stores only while `[watchdog.repair] dry_run` and the new `[watchdog.repair.short] dry_run` are
  both false; the short switch defaults to true and `short` is not listed by default. `repair`
  without `--dry-run` runs once either preset writer is live, and refuses (exit 78) a repair it
  plans of a kind whose writer runs dry, naming that writer's switch and writing and saving
  nothing; its refusal while no writer is live names the switch of each listed kind. The load
  refuses `short` without `account-short`, and sizes `repair_budget_s` by the larger of an adopt and
  a store of all six buttons (252.5 s at the default timeouts, so at least 253 s); `serve` and
  `self-check` refuse it when no notifier carries both the `short` alert and the repair reports.
  The state file keeps each speaker's presence (the pass it last held each button, and since when
  it answered every pass) only while `short` is listed.
- The `wedged` repair: with `wedged` in `[watchdog.repair] kinds` and repair enabled, a pass may
  press POWER once on one speaker whose confirmed `wedged` alert it read, after two reads 5 s
  apart both read wedged, and reads it again 5 s after the press. A speaker that woke into
  playback latches the preset and POWER-press repairs off until `repair-reset` and is reported
  urgently, naming the zone's speaker by name and device id; a later regular pass judges any
  other press, and ends it the same way, before that pass presses any speaker, when it reads the
  speaker playing and the read 5 s after the press could not tell (no answer, nothing named, or
  still wedged: a box that wakes later); a press that read saw in standby worked, and later
  playback does not end it woke. The latch line, a press's report and `repair-reset` name only the
  repairs `[watchdog.repair] kinds` lists (a site without `wedged` keeps 0.2.0's "preset repair"
  and "account repair"), and only a site that lists `clock-reset` is told the clock repair is not
  latched and keeps running. A dry run's report line says it would have pressed POWER, and a press
  that was never sent says so. A press that did not hold, or
  could not be verified, holds its speaker: the watchdog does not press it again, and its `wedged`
  alert keeps going out with a note naming the manual next step, restart the speaker and run the
  new `soundtouch-watchdog release-speaker <device id> [--json]`, which releases that one speaker
  under the state lock (exit 0 released, 1 not held, listing the held ones). `self-check` lists
  each held speaker on a "repair held" line and, in `--json`, under `held_speakers`; `repair-reset`
  releases none. At most one speaker per pass, each at most once per `window_s`. A press that may have
  reached the speaker is the pass's one repair: no account is repaired on that pass. A step that
  sent no key (a read did not read wedged or got no answer, or the press was never sent) leaves the
  account repair free and holds the speaker back for one judging age, the last `verify_after_s`
  (70 s by default): a pass inside that age does not read the speaker for a press, the next
  regular pass does, so a read that missed a really wedged speaker costs it one regular pass, not a
  `window_s`. A dry run's cleared step never holds back the first live press. Until the speaker
  may be read again, its `wedged` alert says why it was not pressed and when it may be tried again. It presses only
  while `[watchdog.repair] dry_run` and the new `[watchdog.repair.wedged] dry_run` are both
  false; the wedged switch defaults to true. The load refuses it with `alerts.confirm_hold_s = 0`
  or a `repair_budget_s` below one press: 130 s at the default timeouts, counted after the clock
  step's share where the clock repair is live, so a site with `clock-reset` live
  needs `repair_budget_s` at least 225 s and `intervals.pass_deadline_s` at least 421 s at the
  default timeouts, two changes beside listing `wedged`. Beside an account repair the budget must
  carry a press and the account repair in the same pass, since a step that sent no key leaves the
  account step only what it did not use: beside a live account repair, `repair_budget_s` at least
  375 s (`intervals.pass_deadline_s` at least 571 s, `intervals.site_pass_s` at least 642 s), and
  with the clock repair live too 470 s (666 s, 737 s); a dry-run account repair below that is
  warned of at start. A plan the whole budget cannot carry says to raise the budget by the same
  rule. `serve` and
  `self-check` refuse it when no notifier carries both the `wedged` alert and the repair reports.
  The mail preview gains a `power-presses` sample. A press found in progress is named as a press
  by its speaker: `self-check` adds it to its "repair running" line and, in `--json`,
  `presses_in_progress`; `repair-reset` prints its own "interrupted: the POWER press on ..." line
  and, in `--json`, `interrupted_presses`. Those keys, `held_speakers` and the "repair held" line
  appear only when they list something, so a state without a press prints the same text and JSON
  as 0.2.0.
- Rollback to 0.2.0: take `wedged` out of `[watchdog.repair] kinds`, release every held speaker
  (`release-speaker` for each one `self-check` lists under "repair held"), and keep this build running until `window_s` has passed since the
  last press and its report was sent. A pass then drops every wedge record, and a state file that
  holds none is saved as 0.2.0 saves it. A state file that still holds a wedge record is read by
  0.2.0 as corrupt: copied to `<state file>.corrupt-<epoch>` and replaced with a fresh state, which
  loses every last-known-good (the first pass takes them again and sends the first-pass summary),
  every alert's count, hold and cooldown, the clock and account repair records with their windows
  and owed reports, the notifier streaks and hourly floors, and the repair latch; while account
  repair is on, 0.2.0 starts with automatic account repair latched off (`state-replaced`), so one
  `repair-reset` follows.
- Rollback to 0.2.0 after `short` was listed: take `short` out of `[watchdog.repair] kinds` and keep
  this build running until `window_s` has passed since the last store, a dry run's included, and
  its report was sent. The first pass without `short` drops every speaker's presence, and a pass
  after that drops every store record whether or not its account is still known, so a state file
  that holds neither is saved as 0.2.0 saves it. One that still holds a store record is read by
  0.2.0 as corrupt, with the losses named above.

### Fixed
- An adopt the service answers with a status that is neither 2xx nor 4xx (a 1xx, or a 3xx such as
  the 303 a server gives a POST it already acted on) is no longer read as adopted from its body:
  it may have been adopted (`unknown`) and its detail names the status, as a server error's does.
  A POWER press, its release and a preset store answered so are likewise never counted as taken.

## [0.2.0] - 2026-12-14

### Added
- The `account-short` preset repair runs. With repair enabled and `account-short` in
  `[watchdog.repair] kinds`, a regular pass repairs at most one account: for each button the
  account's stored copy lost while every speaker still holds it, it adopts the speaker's preset
  into the copy, once the fault is confirmed and the account stood unchanged `quiet_s`. A later
  regular pass judges whether it held; a repair that held replaces the account's alert by its
  report. A repair that did not hold, spread to another speaker or was interrupted latches
  automatic account repair off until `repair-reset`, and every message says so. It writes only
  while `[watchdog.repair] dry_run` and `[watchdog.repair.account] dry_run` are both false; the
  account switch defaults to true. A configuration with the master `dry_run = false` and
  `account-short` in `kinds` (the default) now runs dry-run account re-reads, sends what it would
  write as a preset repair report, and keeps its state through the latching store.
- `repair --speaker <id|ip> [--dry-run] [--json]` repairs one speaker's account now, with the step
  a pass repairs with and bound like a pass: the quiet wait without the state lock, then the lock,
  the pass deadline, and the latch and window read under it. It waits only when waiting can let the
  repair be made: a fault only a `serve` pass can confirm is refused `not-confirmed` at once, and
  a fault back inside its alert cooldown `in-cooldown` at once, saying when the cooldown ends (a
  serve pass after that confirms it, and `repair` can be run after that pass). What a pass saved
  of the account during the wait counts, and a speaker found in another account under the lock is
  refused: "the speaker moved to another account during the wait; run repair again". The speaker
  is its device id, in any case, or its address; an address more than one speaker answers to is
  refused naming each, and a speaker that names no account is said apart from one not found. A
  live run ends `not-verified` and prints from when the next regular pass judges it. Exit 0 a
  repair made or, with `--dry-run`, planned, or nothing to repair (the account read whole, with no
  account-short fault on it); 1 not repaired; 2 could not tell, among it a read under the lock
  that did not see the account whole ("could not tell: the read under the lock did not see the
  account whole", naming the speakers unread).
  It refuses (exit 78) with "repair needs account repair on:
  [watchdog.repair] enabled = true with account-short in kinds (a dry run included)", and without
  `--dry-run` with "repair without --dry-run needs a live account repair: [watchdog.repair]
  dry_run = false and [watchdog.repair.account] dry_run = false; or run it with --dry-run".
- `repair-reset [--json]` clears only the latch that stood when it started, under the state lock,
  and removes no repair record. A repair it finds left in progress is turned interrupted and named, and latches
  account repair off again, as when a pass finds it: the run exits 1 and says to read that
  repair's report, then run `repair-reset` again. It logs and prints who ran it (`SUDO_USER`, else
  the login name, else `uid N`: a name, not proof of identity; a missing name never fails it) and
  when.
- `self-check` lists each repair kind's mode (live or dry run) and the account repair's latch,
  repairs waiting to be judged, and a repair in progress, shown as such without changing the file.
  A `spread` latch adds the report's own sentence: "If you changed a preset yourself in the
  window, reset with `soundtouch-watchdog repair-reset`."
- While account repair is on, a dry run included, a state file that has to be replaced (it could
  not be read and was moved aside) starts with automatic account repair latched off
  (`state-replaced`): the file moved aside may have held a latch or a repair in progress.
- `serve`'s start message names each repair kind's mode.

### Changed
- Linux only, Python 3.15 only (`requires-python = ">=3.15"`). Install with
  `uv tool install --python 3.15 soundtouch-watchdog` (uv downloads Python 3.15 when the machine
  has none); the Compose example runs `ghcr.io/astral-sh/uv:0.13.15-python3.15-trixie-slim`,
  pinned by digest. On Linux:
  - `self-check --json` no longer carries `state_file_write_needed`, and the
    `state-file-not-writable` problem is gone: a save replaces the state file through its
    directory, so a read-only state file never stopped one.
  - `install-service` no longer has a "not Linux" refusal; exit 78 lists the remaining reasons.
    Its refusal of an executable under a home directory now suggests
    `uv tool install --python 3.15 soundtouch-watchdog`.
  - A path part longer than 255 bytes of UTF-8 (the Linux limit) behind a missing directory is
    refused as "a name longer than this system allows"; up to 255 bytes it is reported missing.
    The count was UTF-16 units, so a name of 128 to 255 non-ASCII characters was reported
    missing.
  - A refused read or replace of the state file fails at once instead of retrying for up to
    2 seconds.
- JSON is read and written with pydantic-core (already a dependency) instead of orjson: the
  state file, `--json` output, ntfy requests and `--set` values, on every interpreter,
  free-threaded 3.14t and 3.15t included. orjson is no longer a dependency: it ships no
  free-threaded build and carries four unpatched advisories (PYSEC-2026-4403 to 4406). The bytes
  written are unchanged, and existing state files read as before. The `lib_log_rich` floor is
  8.3.1 and the `lib_layered_config` floor 9.1.0, the releases that dropped orjson too; the
  compose example's `exclude-newer` moves to 2026-12-12T23:07Z, the first whole minute after the
  `lib_layered_config` 9.1.0 upload.
- `serve`, `self-check` and `repair` refuse (exit 78) account repair on, a dry run included,
  unless one configured notifier carries both the `account-short` alert and the repair reports:
  "repair.enabled with account-short in repair.kinds needs one configured notifier that carries
  both the account-short alert and the repair reports ([watchdog.messages.<notifier>]: alerts on,
  account-short not in muted_kinds, and repairs on): no account is repaired without an alert, and
  a repair that held replaces that alert by its report, so without both on one notifier a preset
  could change unreported".
- The load refuses `[watchdog.repair.account] dry_run = false` with a `repair_budget_s` below a
  live repair of all six preset buttons: 245 s at the default timeouts, with
  `intervals.pass_deadline_s` at least 441; beside a dry-run clock repair 275 s (deadline 471);
  beside a live clock repair 340 s (deadline 536, `intervals.site_pass_s` at least 607). The 150 s
  default refuses all three. A dry-run account repair reserves the same figure: `serve`
  warns at start when the budget cannot carry it, and each pass refuses such a plan `no-time`. A
  plan the whole budget can never carry (an account read in more than one wave of
  `timeouts.max_parallel` speakers) is refused `budget-too-small` on every pass, and the
  account's alert names what to raise, for example "raise repair.repair_budget_s to cover it: at
  least 305, with intervals.pass_deadline_s at least 501".
- `accept` and `self-check` name the holder of the state lock neutrally: `accept` waits with
  "waiting for the state lock <path>: another process holds it (a serve pass or another watchdog
  command)" (it said "serve is running a pass"), and `self-check`'s `state lock:` line reads "held
  by another process (a serve pass or another watchdog command); not waited for".
- ai-transparency.md describes this project and states its licence as the MIT License, as
  `LICENSE` and `pyproject.toml` do; it was another project's page, under another licence.

### Fixed
- The GitHub and PyPI links, badges and install commands in README.md, INSTALL.md, SECURITY.md and
  the Quickstart notebook named the project `soundtouch_watchdog`; they now use
  `soundtouch-watchdog`, the repository and distribution name `pyproject.toml` publishes, and the
  INSTALL.md pin example reads `@v<version>` instead of a tag that does not exist.

### Rollback
- The state file keeps the account repair's state (its latch, records and views) under a new
  key, written only while it holds something. 0.1.4 reads the state file strictly: rolled back
  to, it keeps a state file that never held an account repair state; one that does, it reads as
  corrupt, copies to `<state file>.corrupt-<epoch>` and replaces with a fresh state, losing the
  last-known-goods with it.
- Remove the `[watchdog.repair.account]` table from your configuration before rolling back: 0.1.4
  does not know it and refuses the configuration (exit 78).

## [0.1.4] - 2026-12-05

### Changed
- **The per-pass log line names the finding kinds and the duration in its text**, so a journal
  that keeps only the message has them: `site pass: 2 finding(s) [unreachable 1, unregistered 1]
  in 1.3 s; 0 alert(s) and 0 recovery(ies) due, 0 held` (kinds in kind order, each with its count,
  the duration to a tenth of a second; a pass with no findings has no brackets). 0.1.3 logged only
  the total, `site pass: 2 finding(s), 0 alert(s) and ...`. The line's structured fields also
  carry each kind's count as a flat `pass_findings_<kind>` key (`pass_findings_absolute_location`
  for `absolute-location`) beside the nested `pass_findings`, ready to become one queryable field
  each if journald is switched on; it stays off by default.
- The shipped `90-logging.toml` and `.env.example` no longer say journald needs `python3-systemd`:
  lib_log_rich writes the journal socket itself without it.

### Fixed
- **`install-service` restarting a running serve**: `systemctl restart` waits for the old serve
  to stop, which systemd lets take up to the unit's `TimeoutStopSec` (441 s by default), but the
  call was bounded by `command_timeout_s` (120 s), so a slow stop failed the install with exit 2
  while systemd was still stopping it. That one call now gets `TimeoutStopSec` plus
  `command_timeout_s` (561 s by default, growing with the site the stop timeout is sized for);
  every other `systemctl` and `systemd-run` call keeps `command_timeout_s`. Before the restart
  the command prints `stopping the old serve (up to N s)`, on stderr with `--json` so stdout
  stays the one envelope, and not with `--no-start`.

## [0.1.3] - 2026-12-05

### Added
- **HTML mails**: the email notifier sends each message as multipart/alternative, the plain text
  first (unchanged, byte for byte) and an HTML page second: a summary line, a Watchdog card for
  its own notes and what the hourly limit held back, a Site card (the site-wide unreachable alert
  included), one card per speaker with a status badge (ALERT, OK, or a grey DRY RUN for a
  speaker whose repair was only a dry run), its faults with their fixes, recoveries and clock
  repairs, the first-pass summary as a table, and a
  footer naming the host, the version and the `[watchdog.messages.email]` switches for the parts in
  the mail. No image, web font or script; a dark variant for mail apps that honour it. A renderer
  that fails costs only the HTML: the mail goes out as plain text and the error is logged.
- **`mail-preview`**: `--out DIR` writes every kind of mail as an HTML page from made-up data
  (alerts, recoveries, the first-pass summary, the watchdog's notes, clock repairs and a dry run,
  the site-wide unreachable alert, the note of messages the hourly limit held back, the test
  message) and a worst case of eight speakers with every alerting fault kind among them; `--send`
  mails that worst case through the email notifier to the configured recipients instead, its
  subject starting with `[PREVIEW] `. An `--out` that cannot be written, an existing file or a
  directory this user may not write into included, exits 2 with an `io` refusal. It reads and
  writes no state.

## [0.1.2] - 2026-12-04

### Added
- `[watchdog.alerts] unreachable_scope` (`"speaker"`, or `"site"`): with `"site"` the site keeps ONE
  `unreachable` streak, alert and cooldown instead of one per speaker, as a preset guard does. Every
  pass with at least one speaker unreachable grows it, whichever speaker that is; its alert, under
  "Site", names every speaker unreachable when it is sent; it clears on a pass that read every
  expected speaker and found none unreachable. `thresholds.unreachable`, `cooldown_s` and
  `confirm_hold_s` apply to it unchanged. The default `"speaker"` alerts as before; changing the
  setting drops the streaks kept under the other scope without a message.
- `[watchdog.intervals] stale_after_site_intervals` (2) and `lock_wait_margin_s` (30), formerly fixed
  in code.
- `[watchdog.timeouts] stream_max_redirects` (5) and `service_max_bytes` (4 MiB), formerly fixed in
  code.
- `[watchdog.alerts] failing_passes_reported_at` (3) and `account_ending_chars` (4), formerly fixed in
  code. `account_ending_chars` also sets how much of an account a changed or lost account binding
  and `accept`'s output show, and an account changed to one that ends alike now shows enough
  characters to tell the two apart (formerly "was ...0001, now ...0001").
- `[watchdog.ntfy] urgent_priority`, `default_priority`, `urgent_tags` and `default_tags`, formerly
  fixed in code.
- `[watchdog.repair] resolve_budget_s` (12 s), formerly fixed in code.
- `[watchdog.service_manager] restart_sec_s` and `stop_margin_s` (60 s each), which `install-service`
  writes into the unit as `RestartSec=` and the margin of `TimeoutStopSec=`; formerly fixed in code.
  Run `install-service` again after changing them.
- `[watchdog.service_manager] command_timeout_s` (120 s, 90..3600): how long each `systemctl` and
  `systemd-run` call of `install-service` may take; the sandboxed `self-check` it runs gets 10 s less
  as its `RuntimeMaxSec=`. Formerly fixed in code; the clock repair keeps its own timeouts.
- `[watchdog.repair.clock] fallback_server` (`pool.ntp.org`): the clock repair's last time source,
  formerly fixed in code; empty for none. An empty `fallback_server` with an empty `ntp_servers` is
  refused at load (exit 78), since the default gateway may be absent at repair time: list the gateway
  in `ntp_servers` explicitly.

### Changed
- **The shipped `[watchdog]` defaults are grouped**: `60-watchdog.toml` is split into
  `60-watchdog-site.toml`, `61-watchdog-intervals.toml`, `62-watchdog-timeouts.toml`,
  `63-watchdog-alerting.toml`, `65-watchdog-notifiers.toml` and `66-watchdog-repair.toml` (with
  `67-watchdog-service-manager.toml` for the new `[watchdog.service_manager]`), beside
  `64-watchdog-messages.toml`; CONFIG.md, "Where each setting lives", names the file of each table.
  Every table and key keeps its name and value, so a `config.toml`, an environment variable and the
  `install-service` drop-in work unchanged. `config-deploy` removes the old `config.d/60-watchdog.toml`
  an earlier `config-deploy` wrote while it is byte for byte as written (every value commented out,
  so it sets nothing); one that differs is left in place and named in a warning, since a key
  uncommented in it still applies: move that key to `config.toml`, then delete the file.
- **Every command runs in the watchdog's own environment**: the runner behind `install-service`
  (`systemctl`, `systemd-run`) and the clock repair (`ip`, `ssh`) builds each child's environment
  from the watchdog's own, and a caller can only set or replace variables (`LC_ALL=C`) or leave out
  names by prefix. It no longer takes a whole environment from its caller, so no caller can start
  a command without `PATH` and `HOME`, or on Windows without `SystemRoot`, which a child cannot
  start without. Every caller already handed over a copy of the watchdog's environment, so nothing
  a command sees changes.

### Fixed
- **The sdist holds only the repository's files**: hatchling reads only the root `.gitignore`, so
  local working trees ignored by their own nested `.gitignore` or by `.git/info/exclude` were packed
  into the sdist too, one of them with a link to an absolute path that made the sdist impossible to
  unpack and `make build` fail. They are now excluded in `[tool.hatch.build.targets.sdist]`.

## [0.1.1] - 2026-12-04

### Added
- **At most one message an hour per notifier** (`[watchdog.alerts] min_interval_s`, default
  `3600`): whatever is due, each notifier is sent no more than one message per interval, so a fault
  that loops (a speaker dropping off and coming back every pass, passes failing and completing in
  turn, serve restarted every minute by its service manager) cannot turn into a message every pass.
  The per-fault cooldown bounded each fault alone, not their sum, and every start sent its own
  message. A held message is not lost: what it carried stays owed and rides the next message; an
  alert that fell due stays owed even once its fault cleared and then goes out with its recovery; a
  held start message or failing report is named in the next message, or in a note sent on its own
  once the floor opens. The floor is kept in the state file, so a restart does not reopen it. See
  CONFIG.md, "The hourly floor".
- **Clock repair over ssh (opt-in)**: with `clock-reset` in `[watchdog.repair] kinds`, a speaker
  whose clock a power cut reset is set right on the first pass that finds it. The watchdog reads the
  clock again, runs `ntpd -q -n -p <source>` on the speaker over ssh (the `[watchdog.repair.clock]`
  `ntp_servers` in order, then this host's default gateway, then `pool.ntp.org`, until one
  succeeds), and checks the result with a fresh read; a clock that held raises no alert, one that
  did not keeps its `clock-reset` finding. Each speaker is tried at most once per `window_s`; an
  attempt where ssh never got in is retried on the next pass, and an attempt cut off by a kill is
  marked interrupted. It is off by default and a dry run until `dry_run = false`; a clock-only
  repair needs no `speaker_service_url` and no confirm hold. Every attempt, dry runs included, is
  reported under the new `repairs` message switch (the clock before and after, each source with its
  exit status, a `Fix:` line naming the `ssh-keygen -R` command when the speaker's host key
  changed, the result and when it may be tried again), and the speaker waits until a notifier took
  the report. The speakers' host keys are learnt into `known_hosts` in the state directory.
  `self-check` reports an `ssh-missing` problem while the repair is live and its ssh is not found.
  A speaker's clock is judged against the moment it was read, not the end of the pass. Supported
  on the systemd route; the Compose image has no ssh, and `docs/examples/compose.yaml` carries a
  recipe for a derived image. See CONFIG.md, "Repair: the speaker clock".
- **Message switches per notifier**: `[watchdog.messages.email]` and `[watchdog.messages.ntfy]`
  each switch off the start message, the corrupt-state notice, alerts, recoveries, the first-pass
  summary, the failing-passes report and "passes complete again" (all default on), and
  `muted_kinds` lists alert kinds that notifier never sends. A recovery goes only where its alert
  goes, a part no notifier carries is settled at once, and an alert kind no notifier carries is
  counted but never held or alerted; a corrupt notice no notifier carries is logged as a warning
  naming where the file was moved. When every message is switched off for every configured
  notifier, `self-check` reports a `sends-nothing` problem and `serve` logs a warning at its
  start. See CONFIG.md, "Messages: which notifier is sent what".
- **A notifier with every message switched off is not watched for health**: its failing streak is
  dropped at the next start or pass, and `serve` raises no `notifier-failing` alert and
  `self-check` no problem for it (it would otherwise repeat for ever, as nothing is sent through
  it to end the streak). An earlier `notifier-failing` alert for it is closed with a "fine again"
  recovery through the other notifier, as for a removed notifier. Switched back on, it starts
  fresh.
- **`accept`**: makes the current state the last-known-good after a deliberate change (a preset,
  an account, a retired speaker). A speaker read completely is taken as it is now and the alerts
  that difference raised are cleared without a recovery message; a speaker the service no longer
  lists is retired along with its alerts. `--dry-run` previews the change without saving it.
- **`test-alert`**: sends one clearly labelled test message through each configured notifier (and
  the heartbeat with `--heartbeat`), trying every notifier even after one fails, so a broken
  notifier can be found and fixed without waiting for a real fault. It touches no state.
- **`self-check`**: checks that the current user, with the current configuration, can run
  `serve` - the configuration, a notifier being configured, and read/write/lock access to the
  state file and its directory - and summarises what the state says: the last completed pass and
  its age, failing passes, an unreported corrupt state, alerting keys, failing notifiers.
- **`install-service`**: installs `serve` as a systemd unit (Linux, systemd 242+, as root), with
  `User=`/`Group=`/`StateDirectory=` and a stop timeout sized from the configuration, then
  verifies it as the user it runs as via a sandboxed `self-check`. `--print` previews the unit and
  its configuration drop-in without writing, starting, or needing root. See `INSTALL.md`,
  "Running as a service".
- **A Docker Compose example** (`docs/examples/compose.yaml`) for running `serve` without systemd:
  one service on the uv-maintained image, pinned by uv version tag and digest, with a pinned
  package version and the `uv_resolution` config's `exclude-newer` so every dependency resolves the
  same on every host, external named volumes for the state directory and uv's cache, and the
  secrets kept out of the file itself. `compose.prerelease.yaml` runs a locally built wheel until
  the package is on PyPI. See `INSTALL.md`, "Running as a service", which also covers installing
  the systemd route from a wheel before the first release and where that route's settings and
  secrets go.
- **The `httpx`, `httpx2`, `httpcore` and `httpcore2` loggers are floored at `WARNING`**,
  whatever `[lib_log_rich]` `console_level`/`backend_level` are set to: their `INFO`/`DEBUG`
  lines can otherwise carry a secret token in a request URL or a response header. Documented in
  `CONFIG.md` beside `extra_max_value_chars` (which also caps a failing pass's traceback).

### Changed
- `lib_layered_config>=9.0.4` (was 7.7.0): 9.0.0 removes the `lib_layered_config.examples` shim and
  `lib_layered_config.deploy.LinuxDeployment`, so with the old floor a fresh install that resolved
  9.0.0 failed at import. `DeployAction` (and `DeployResult`) are imported from the package root,
  and the app layer's `config.d` path comes from the resolver's own `destination_for(Layer.APP)`
  (the same path, with or without a profile or `LIB_LAYERED_CONFIG_ETC`).
- The `lib_log_rich` floor is 8.2.2 (was 8.1.2): 8.2.0 backs off from an unreachable Graylog
  instead of stalling the log queue. The `lib_cli_exit_tools` floor is 2.5.0 (was 2.4.1) and the
  `filelock` floor (Python 3.11+) is 4.3.1 (was 4.2.9). The Docker Compose example's
  `exclude-newer` moves to 2026-12-04T08:54Z, the first whole minute after the `lib_layered_config`
  9.0.4 upload, the newest of all the raised floors, so the floors resolve there.
- **lib_log_rich 8.1.1.** An unknown key in `[lib_log_rich]` or `[lib_log_rich.payload_limits]` is now
  refused as `lib_log_rich.<key>: Extra inputs are not permitted` (exit 78 for the commands that read
  the configuration, as for `[email]`); it used to be dropped silently, leaving the intended setting at
  its default. An unexpected error in `send-email` or `send-notification` logs its traceback as the
  `send_traceback` field, and the SMTP failure at DEBUG as `smtp_traceback`, every URL cut to its
  host as `serve` does: lib_log_rich 8 renders a record's own traceback on every sink (the console,
  journald's `MESSAGE`) without scrubbing it, so a cause quoting a URL with credentials would have
  been shown as written. A long console log line is no longer wrapped at 80 columns when stderr is not a terminal (a
  systemd service, a log file), so one event stays one record.
- **Synced with bitranox_template_py_cli 2.4.1.** The `[email]` settings are read into btx_lib_mail's
  `ConfMail` (the file keys `smtp_hosts`, `use_starttls`, `timeout` are unchanged); a refused value names
  the file key (`email.timeout: ...`) and an unknown key is refused as `email.<key>: unknown key` (exit 78).
  A non-ASCII SMTP user name or password is now sent with UTF-8 AUTH PLAIN instead of being refused. An
  invalid `--profile` name and a malformed or conflicting `--set` exit 2 for every command (exit code
  change), checked before the configuration loads. A refused `LOG_*` variable or logging table still stops
  every command with exit 78, and an invalid section is still one `Error:` line.
- **`[watchdog.heartbeat] start_message` moved to `[watchdog.messages.<notifier>] start`.** The
  old key is refused (exit 78) with a message naming the new one; set `start = false` in each
  notifier's table that should not be sent the start message.
- **The corrupt-state notice is no longer forced on.** It was sent at start even with the start
  message off; it is now sent where `[watchdog.messages.<notifier>] corrupt_state` is on, alone
  when `start` is off.
- **A refused attachment exits 77, not 1 with a traceback (exit code change).** An attachment
  btx_lib_mail's security checks refuse (a blocked extension, a file under a blocked directory, a
  symlink, a file over the size limit) made `send-email` exit 1 with
  `Error: Unexpected error - Attachment security violation (...)` and log the refusal with a
  traceback, as if the program had crashed. It now exits 77 (`ExitCode.ATTACHMENT_REFUSED`,
  sysexits `EX_NOPERM`: not permitted by policy) with one line,
  `Error: Attachment refused by security policy - <the library's reason>`, logs no traceback, and
  delivers nothing. A script that checks for 1 after a refused attachment must check for 77. With
  `email.attachments.raise_on_security_violation = false` the attachment is still skipped with a
  warning and the message sent, as before.
- `lib_layered_config` floor raised to `>=7.0.1`, which converts an unquoted `.env` value the
  same way the environment layer does (`true`/`false` to a boolean, an all-digit value to a
  number, a JSON list or object to one, and `null`/`none` to empty - except for a secret key such
  as a password or token, where `null`/`none` stay the text written). A text field that is a
  credential or a name (`watchdog.admin.username`, `watchdog.admin.password`,
  `watchdog.ntfy.token`, `watchdog.ntfy.topic`, `watchdog.alerts.site`, `email.smtp_username`,
  `email.smtp_password`) reads an unquoted all-digit `.env` or environment value back as the
  digits written. Every other conversion of one of those fields is refused by the section that
  holds it (exit 78, naming the key; a command that does not read that section is not stopped): an
  unquoted `true`/`false`, list, object or `null`/`none`, a number that is not a plain integer
  (`1e3`, `1.50`, `3.5`; a JSON integer member written `-0` reads as `0`), and any number from a
  TOML file or `--set` (`0x1F`, `1_000`, `123456`), whose written text cannot be recovered from the
  number. Write the value quoted - `"..."` in
  `.env` or a TOML file, `--set 'key="..."'` on a command line - to keep it text. See `CONFIG.md`,
  ".env File Support".
- `python-dotenv>=1.2.4` is a declared dependency now that logging reads the `LOG_*` lines of a
  `.env` itself (see Fixed); it was already installed, through `lib_log_rich`.
- `btx_lib_mail` floor raised to `>=4.0.0`, for the SMTP session deadline (see Fixed). 4.0.0 also blocks
  the dangerous attachment extensions of both platform families on every platform, so
  `send-email` on Linux or macOS now refuses an `.exe`, `.bat`, `.ps1` or `.dll` attachment by
  default (and on Windows an `.sh` or `.py`) unless `[email.attachments]` says otherwise; the
  refusal exits 77 (see the attachment entry above).
  Since 3.0.1 it refuses at load (`serve` exits 78) SMTP host
  forms 2.0.0 accepted and then failed on at send time: **several hosts in one string**
  (`smtp.a.example:587,smtp.b.example:587`, the comma form `README.md` documented until now; give
  several hosts as a JSON array, one host per entry), an **unbracketed IPv6 address** (`fe80::1`;
  write `[fe80::1]` or `[fe80::1]:25`) and a **port with no host** (`:25`). A host string with a
  second colon after its port (`smtp.example.com:587:extra`) is still refused, as an invalid port.
  `README.md` now shows only forms 3.0.1 accepts, and its `.env` examples use the short
  `EMAIL__<KEY>` names a `.env` file needs (the prefixed names it showed were loaded under a
  section nothing reads).

### Security
- **A refused `[lib_log_rich]` table keeps the shipped scrubbing.** Logging then falls back to
  lib_log_rich's defaults so commands that read no configuration still run, but those defaults scrub
  only `password`, `secret` and `token`, matched by exact field name: the shipped `smtp_password`
  pattern was dropped. The fallback now carries the shipped `scrub_patterns`.
- **A relay that echoes the SMTP password reshaped no longer leaks it into a failed send's reason.**
  The reason already removed the password and the two base64 forms smtplib sends it in, but only
  quoted exactly: an echo without its `=` padding, wrapped across reply lines, or cut short passed
  through. Each form is now redacted from its first eight characters on, whitespace allowed
  between them, as far as the reply keeps following it.
- **The CLI's own output lines carry no control character.** Several lines quote text the
  watchdog did not write: the paths `config-deploy` and `config-generate-examples` report (built
  from `HOME`, `XDG_CONFIG_HOME` or `--destination`), a configuration error quoting a config
  file, a relay's reply in a failed send. A carriage return, BEL or escape sequence in any of them
  reached the terminal as is and could rewrite what the operator saw. The writer every command
  prints through now removes them from each line and keeps the line breaks. `--json` output is
  pure ASCII instead, every other character escaped (`\u00ad`), so a name in it still matches
  what the service holds on any console: orjson escaped only the C0 controls, and a cp1252 pipe
  degraded what it could not encode. `config` is covered too: its JSON is that same ASCII, and its
  human display, which lib_layered_config renders, spells each control or format character in a
  value or section name as its TOML escape (`\u202E`), where the library passed a bidi
  override, soft hyphen, line separator or C1 control through, and printed a top-level string
  (`config --section <name>`) verbatim, ESC sequences included.
- **`config-deploy` leaves every permission decision to `lib_layered_config`, which never reads
  `.env` for it.** The command read `[lib_layered_config.default_permissions]` through its own
  configuration, a `.env` found upward from the working directory included, and applied only
  `enabled` from it: a configured or `--set` per-layer mode (`user_directory = "0o750"`) was never
  applied, while a `.env` holding `..._ENABLED=false` turned permission setting off. It now passes
  its options and any `--set` of that section to one `deploy_config` call; the library reads the
  section from the configuration files the deploy does not target and the environment, applies
  each target's configured modes, and refuses a malformed, unsafe or unknown setting before
  anything is written: exit 78, one `Error:` line per problem naming the key and where it was set,
  and a hint in the CLI's own spelling when both mode options would deploy past it. A string mode
  outside 0..0o7777 or not a plain octal literal (`"10000"`, `"-1"`, `"7_5_0"`) no longer falls
  back to the default silently, a non-boolean `enabled` no longer prints a raw validation error,
  and the section set to a non-table (`--set lib_layered_config.default_permissions=5`) no longer
  crashes with exit 1. A bare integer mode is refused, because it is read as DECIMAL (`400` is
  `0o620`). **Group write and an execute bit on a deployed file are now refused** like world write,
  in a configured mode and in `--dir-mode`/`--file-mode` alike. `--no-permissions` together with a
  mode option is a usage error (exit 2). The files a deploy targets are never read for it, so
  `config-deploy --force` replaces a broken user file; a file of another layer that does not load
  still stops it with 78.
- **An email attachment allow or block list given in a form it cannot be read in is refused
  instead of silently ignored.** A comma-separated value (`.pdf,.txt` in an environment variable
  or `.env`) arrives as one string, and the validators turned any value that was not a list into
  "not configured", so btx_lib_mail's default lists applied in place of the configured ones. A
  list or tuple is read as its items (an empty one still means not configured), a set is kept as
  given, an empty value means not configured, and anything else fails validation naming the
  setting and the accepted form (a JSON array such as `[".pdf", ".txt"]`). `smtp_hosts` and
  `recipients` no longer turn a tuple or another non-list value into an empty list. The shipped
  `50-mail.toml` and `.env.example` documented the comma form for all six list settings; they now
  show the JSON-array and per-index forms.

### Fixed
- **On Windows, the clock repair's `ssh-keygen -R` fix line works when pasted.** It quoted the
  `known_hosts` path by POSIX shell rules, which wrap every Windows path in single quotes that
  cmd.exe passes on as part of the path. On Windows the line now takes the double quotes a
  program's command line uses, and only where a word needs them; POSIX quoting is unchanged.
- A failure while shutting down logging no longer replaces the command's result: `main()` used to
  end in a `RuntimeError` traceback ("Queue worker failed to stop within the allotted timeout") when a
  log sink such as an unreachable Graylog stalled lib_log_rich's queue, losing the exit code of a
  finished command. It now prints one warning on stderr and keeps the exit code.
- **The installed service starts again: the unit hides the homes with `ProtectHome=tmpfs`.**
  lib_layered_config 7.1.1 and later refuse a configuration location they cannot check, and
  `ProtectHome=yes` made the run user's home under `/home` impossible to enter, so
  `install-service`'s sandboxed check, and `serve` itself after a restart, exited 78 with
  `<home>/.config/soundtouch-watchdog/.env cannot be read: Permission denied`. `tmpfs` mounts an
  empty `/home`, `/root` and `/run/user` instead: the homes stay hidden, and the user layer and its
  `.env` read as absent; the configuration still comes from the app layer. Run `install-service`
  again on an existing install to get the new unit.
- **A digit-only `.env` value no longer stops logging setup with `Input should be a valid string`.**
  lib_layered_config 7.1 reads an unquoted `.env` or environment value that spells a number
  losslessly as an int, so `LIB_LOG_RICH__SERVICE=4711` reached the logging section's text settings
  as a number and was refused. `service` and `environment` now turn such a number back into the
  text that was written; numeric settings still read as numbers and a value that is not text is
  still refused. The credential and name fields of the other sections already restore their digits
  where the layer allows it.
- **A refused `[lib_log_rich]` table is announced by every command.** Logging then runs on its
  defaults; a command that reads the configuration already exited 78 naming the key, but `info`,
  `config-deploy` and the other commands that read none ran without a word about it. Every command
  now prints one `Warning: logging runs on its defaults: <reason>` line on stderr first.
- **A refused mail option is told in one line.** `send-email` and `send-notification` with an
  invalid override (`--timeout -5`, a malformed `--smtp-host`) printed pydantic's multi-line report,
  type tag and documentation URL included. They now print one line like a refused `[email]`
  section, `Error: Invalid option value - email: timeout must be positive, got -5.0`, and still
  exit 22.
- **Logging takes only the `LOG_*` lines of a `.env`.** Logging used to copy every line of the
  nearest `.env` into the process environment, so a later configuration load (`config --profile`,
  the deploy's permission read) took an app-prefixed line such as
  `SOUNDTOUCH_WATCHDOG___EMAIL__FROM_ADDRESS` for the environment layer, and a prefixed
  `default_permissions` line refused `config-deploy`. Now only `LOG_*` lines are copied, never over
  a variable that is already set. With `--env-file` that file is the one read, so a `LOG_*` value
  it holds counts like one from the environment (a refused one stops every command with exit 78);
  without it, the nearest `.env` from the working directory up to the project root. There is no
  `${VAR}` expansion (the configuration loader has none either), and a file that
  is not a regular file or is over the loader's 10 MiB cap is skipped: an `--env-file` naming a
  FIFO no longer hangs.
- **Logging no longer stops a command run from a directory its user cannot enter.** Logging's
  `.env` search changed into the working directory, so any command run as the service account from
  an admin's home (`sudo -u soundtouch-watchdog soundtouch-watchdog self-check` from `/root`)
  stopped with exit 13 and only `PermissionError: ... Permission denied`. That search now walks the
  path without changing directory and passes over a directory it cannot enter. On Python 3.14 that
  makes such a run work; on 3.10 to 3.13 a command that reads the configuration still exits 78
  with `Permission denied: '<cwd>/.env'`, from the configuration loader's own `.env` search
  (`Path.is_file()` raises there), until that is fixed in `lib_layered_config`. Run from a
  directory the account can enter (`cd /` first) meanwhile.
- **A mail stuck with a slow SMTP relay now ends at its budget, and no more are started beside
  it.** A relay that trickles its reply a byte at a time, each byte inside the socket timeout,
  held an abandoned send's thread and SMTP connection for as long as it kept sending, and every
  later alert started one more of each. Each host's SMTP session is now cut when what is left of
  `watchdog.timeouts.email_budget_s` runs out, so the send ends at about its budget (a name
  lookup, of the relay or of this host's own name for EHLO, is not interrupted). Until it
  has ended, each further email send of that `serve` fails at once (a failed outcome saying the
  previous mail is still with its relay), so it keeps at most one open.
- **A refused state directory reached through a symbolic link names the directory at fault.**
  With the `[watchdog.state]` directory (or a directory above it) a link into a tree `serve`'s
  user may not enter, the refusal named the directory holding the link, which that user can
  enter. It now follows the link and names the directory it may not enter.
- **On Windows, a state path that can never exist is refused instead of read as missing.** A
  name over 255 characters, and a path that runs on through a loop of symbolic links, are both
  reported by Windows as "not found", so `check` said the state file was missing and `serve`
  refused only later, quoting the system's "not found" when it tried to make the directory. Both
  are now refused at the start with their own reason, as on Linux. So is a whole path of 260
  characters or more (Windows' MAX_PATH) while long paths are off (`LongPathsEnabled` not 1),
  every name in it short: Windows reports that as "not found" too. The refusal names both ways
  out, turning long paths on or a shorter `[watchdog.state]` directory.
- **Two `--set` values that conflict are a usage error instead of a crash.** One giving a key a
  value and a later one putting a key under it (`--set a.b=1 --set a.b.c=2`) ended every command
  with a `TypeError` traceback (exit 22); it now exits 2 naming both keys. `config-deploy` also
  refuses a malformed `--set` with exit 2 when the configuration did not load, where it was
  ignored.
- **`email.smtp_hosts` and `email.recipients` set to nothing mean not configured.** A bare YAML
  key or an environment `null` was refused as "Input should be a valid list" for both settings.
  Both now read `None` as an empty list.
- **An exception whose own text cannot be read no longer ends `serve` when raised at the top of
  a failing pass's chain.** `serve`'s own rendering of an exception into one line now falls back
  to the same stand-in text the standard library's own traceback formatter uses rather than
  letting the broken `__str__` raise a second time; every other place in the codebase that put an
  exception's text on a line is guarded the same way.

## [1.7.2] - 2026-09-12

### Fixed
- **`--set` overrides now report the CLI as their source.** `Config.with_overrides` returns the
  merged data with the ORIGINAL provenance map by design, so an overridden key kept naming the
  file it replaced and `config` sent a reader to a file holding the old value. The override path
  rebuilds provenance, naming layer `cli` with no path for exactly the keys `--set` supplied and
  leaving every other key's source alone.

## [1.7.1] - 2026-08-01

Re-release of 1.7.0, which was tagged but never published: PyPI rejected the upload because
that filename had been used by a file that has since been deleted, and PyPI never permits
filename reuse. Package contents are identical to 1.7.0.

## [1.7.0] - 2026-08-01 [NOT PUBLISHED]

### Added
- **`adapters/cli/safe_console.py`, an encode-safe replacement for `click.echo`.** A Windows console at
  codepage 1252 gives Python an `errors="strict"` stream, so writing a check mark raises
  `UnicodeEncodeError: 'charmap' codec can't encode character '✓'` and the command exits 1 *after*
  its work has already succeeded. Click does not protect against this, and Rich raises the same way
  through its own writer. `safe_console.echo` degrades at the sink, so a UTF-8 terminal and every email
  body still receive the character and only a stream that cannot encode it sees `[OK]` / `[X]` /
  `[!]`; `safe_console.safe_stream` wraps a writer handed to Rich.

  The template itself never emitted such a character, but nine repos derived from it have since
  drifted into doing so, which is why the protection and its guard now ship from here.

### Changed
- All 21 `click.echo` call sites route through `safe_console.echo`. `tests/test_safe_console.py` asserts that
  no module calls `click.echo` or builds an unwrapped `Console(file=sys.stdout)` again, so a project
  scaffolded from this template keeps the property by construction.

## [1.6.2] - 2026-07-24

### Fixed
- CI (scheduled runs install the latest ruff) went red on `PLR0917` (too many positional arguments) for the four CLI command callbacks. Their option parameters are now keyword-only, which matches how Click actually invokes them (`f(ctx, **ctx.params)`) and drops the positional-argument count without suppressing the rule.

### Changed
- Removed the blanket `[tool.ruff.lint].ignore` list and fixed each cause at the root instead of silencing it: `RUF002` (en-dash to ASCII hyphen), `RUF022` (sorted `__all__`), `TC001`/`TC002`/`TC003` (typing-only imports moved into `TYPE_CHECKING`), and `TC006` (quoted `cast()` type expressions).
- Added `[tool.ruff.lint.flake8-type-checking] runtime-evaluated-base-classes = ["pydantic.BaseModel"]` so the Pydantic models keep their field-type imports at runtime while the type-checking rules still apply everywhere else.
- Genuinely deferred imports (the root/commands circular-import break, lazy heavy imports) now carry a narrow, documented `# noqa: PLC0415`; unjustified deferred imports were moved to module top. Deferred imports inside tests remain a deliberate idiom and are scoped-ignored.

## [1.6.1] - 2026-07-20

Re-release of 1.6.0. PyPI rejected the 1.6.0 upload because that filename was previously used by a file that has since been deleted, and PyPI never permits filename reuse. Package contents are identical to 1.6.0.

### Added
- `send_email()` and `send_notification()` accept an optional `transport` argument, exposing btx_lib_mail's `Transport` port so a delivery double can be injected at a real seam instead of monkeypatching `smtplib`.

### Fixed
- Mail tests failed against btx_lib_mail 1.5.0, which streams the message over the wire protocol directly (MAIL/RCPT plus DATA or BDAT) instead of calling `smtp.sendmail()`. The suite now injects a recording transport and asserts delivery intent (envelope sender, recipients, host failover order, credentials, payload), so it no longer depends on the library's internals.
- `ConfMail.smtp_password` is a `SecretStr` as of btx_lib_mail 1.5.0 and is now unwrapped before comparison.
- `config-deploy` emits an ASCII marker so it cannot crash on a cp1252 Windows console.
- `validate_profile` normalised to raise `ValueError`.
- DEVELOPMENT.md referenced a `make test-slow` target that no longer exists (4 places); the target is `make testintegration`. It also documented the SMTP username environment variable as `EMAIL__SMTP_USER`, but the field is `smtp_username`, so the correct name is `EMAIL__SMTP_USERNAME`.

### Documentation
- DEVELOPMENT.md documents the SMTP test seam: inject a `transport` double instead of patching `smtplib`, and leave `transport` off the application ports.

### Changed
- Raised the `btx_lib_mail` floor to `>=1.5.0`, which the injected transport seam requires. Other dependency floors refreshed and the current bmk Makefile adopted.
- CI: configurable pytest marker exclusion, pip-audit scoped to the project dependency tree with direct-URL dependencies filtered out, `actions/checkout` v7 and `actions/cache` v6.
- `codecov-cli` disabled (it capped `click<8.3.0` and held click on CVE-2026-7246); the redundant PYSEC-2026-2132 ignore dropped.
- LF line endings pinned via `.gitattributes`; file modes normalised so the executable bit is set only on shebang scripts.
- Quickstart notebook installs the package with uv.

## [1.6.0] - 2026-07-20 [NOT PUBLISHED]

Tagged and released on GitHub, but never published to PyPI: the upload was rejected because the `1.6.0` filename had been used by a previously deleted file. Superseded by 1.6.1, which carries the same changes.

## [1.5.4] - 2026-06-14

### Changed
- Added a `typed_click.py` facade wrapping rich-click's `option` / `version_option` decorators behind explicit, fully-known signatures, keeping the CLI strict-clean under pyright 1.1.410 (`reportUnknownMemberType`) without disabling the rule (ignore isolated to the facade).
- Bumped internal dependency floors: `lib_cli_exit_tools>=2.3.2`, `lib_log_rich>=6.3.5`, `lib_layered_config>=5.5.2`, `btx_lib_mail>=1.3.2`.

## [1.5.3] - 2026-03-30

### Changed
- Bumped Codecov GitHub Action to V6
- Updated CVE exclusion list: removed stale entries, added inline documentation for remaining exclusions
- pip-audit set to warning-only to reduce CI noise

### Fixed
- Email transport: minor improvements to SMTP handling

## [1.5.2] - 2026-03-05

### Fixed
- Re-release as 1.5.2: PyPI rejected 1.5.1 due to filename reuse after prior upload deletion

### Changed
- `get_permission_defaults()` now returns a `PermissionDefaults` Pydantic model instead of a raw dict, with typed field access and `dir_mode_for()`/`file_mode_for()` methods
- `EmailSpy` now stores captured calls as `CapturedEmail` and `CapturedNotification` frozen dataclasses instead of `list[dict[str, Any]]`

### Added
- Tests for `--env-file` CLI option (argument passing, validation, end-to-end integration)

## [1.5.1] - 2026-03-05 [YANKED]

### Changed
- `get_permission_defaults()` now returns a `PermissionDefaults` Pydantic model instead of a raw dict, with typed field access and `dir_mode_for()`/`file_mode_for()` methods
- `EmailSpy` now stores captured calls as `CapturedEmail` and `CapturedNotification` frozen dataclasses instead of `list[dict[str, Any]]`

### Added
- Tests for `--env-file` CLI option (argument passing, validation, end-to-end integration)

## [1.5.0] - 2026-03-02

### Added
- `--env-file PATH` global CLI option to load an explicit `.env` file instead of searching upward from the working directory
- `dotenv_path` parameter added to `GetConfig` protocol, config loader, and in-memory adapter
- `__all__` to `__init__conf__.py` listing all public symbols
- `@pytest.mark.integration` marker on email integration tests

### Fixed
- Subprocess tests (`test_module_entry_subprocess_help`, `test_module_entry_subprocess_version`) now pass without editable install by setting `PYTHONPATH` to `src/`
- pip-audit CVE-2025-8869 ignore (pip is environment-level, not a project dependency)

### Changed
- CI workflow: dynamic Python version matrix extracted from `pyproject.toml` classifiers
- CI workflow: ruff cache restricted to GitHub-hosted runners
- CI workflow: bandit reads configuration from `pyproject.toml` (`-c pyproject.toml`)
- CI workflow: Codecov upload uses dynamically resolved latest Python version
- Release workflow: `actions/upload-artifact` upgraded to v7
- Added `[tool.hatch.metadata]` and `[tool.bashate]` sections to `pyproject.toml`
- Documentation updates: CONFIG.md, README.md, DEVELOPMENT.md for `--env-file` option

## [1.4.1] - 2026-02-13

### Fixed
- `reset_git_history.sh`: fixed shellcheck SC1083 warning by quoting `HEAD^{tree}` and normalized indentation to 4 spaces (shfmt)

### Changed
- Updated Makefile from v2.2.1 to v2.3.3
- Bumped dependency minimums: `lib_cli_exit_tools` >=2.3.0, `lib_log_rich` >=6.3.3, `lib_layered_config` >=5.4.1
- Added CVE ignore entries for CVE-2026-26007 and CVE-2026-25990
- Updated CI/CD workflows and added Bash 4+ requirement for macOS

## [1.4.0] - 2026-02-13

### Changed
- **Build automation**: replaced `scripts/` directory with `bmk`-based Makefile (`uvx bmk@latest`); all build, test, bump, push, and release tasks now delegated to `bmk`
- Makefile updated to v2.2.1 with alias targets, trailing argument forwarding, and new commands (config, email, info, logdemo)

## [1.3.1] - 2026-02-13

### Fixed
- `tests/test_metadata_sync.py`: replaced `importlib.metadata` lookups with direct `pyproject.toml` reads - tests no longer fail when the package is not installed in the test environment (uvx)
- Makefile `dev` target now correctly installs dev extras (`uv pip install -e ".[dev]"`)

### Changed
- CLAUDE.md: updated project structure trees to reflect actual codebase (added `entry.py`, `domain/errors.py`, `adapters/memory/`, `adapters/config/permissions.py`, `adapters/email/validation.py`; removed deleted `traceback.py`)
- CLAUDE.md: rewrote Make targets table to match new `bmk`-based Makefile (added aliases, new targets; removed obsolete `menu`, `test-slow`)
- CLAUDE.md: corrected versioning documentation - runtime metadata is served from `__init__conf__.py` constants, not `importlib.metadata`
- CLAUDE.md: replaced stale `scripts/` instrumentation section with `bmk` delegation note
- CLAUDE.md: updated `make test-slow` references to `make testintegration`

## [1.3.0] - 2026-02-01

### Added
- **File permission options for `config-deploy`**: `--permissions/--no-permissions`, `--dir-mode`, `--file-mode`
- **Configurable permission defaults** in `[lib_layered_config.default_permissions]` (app/host: 755/644, user: 700/600)
- **Octal string support** in config files (`"0o755"`, `"755"`, or decimal `493`)

### Changed
- `deploy_configuration()` accepts `set_permissions`, `dir_mode`, `file_mode` parameters
- CONFIG.md: comprehensive CLI options reference, `sudo -u` deployment examples

## [1.2.1] - 2026-02-01

### Changed
- **Profile validation** now delegates to `lib_layered_config.validate_profile_name()` with comprehensive security checks:
  - Maximum length enforcement (64 characters)
  - Empty string rejection
  - Windows reserved name rejection (CON, PRN, AUX, NUL, COM1-9, LPT1-9)
  - Leading character validation (must start with alphanumeric)
  - Path traversal prevention (/, \, ..)
- `validate_profile()` now accepts optional `max_length` parameter for customization

### Added
- `40-layered-config.toml` in `defaultconfig.d/` documenting lib_layered_config integration settings
- Profile validation tests for length limits, empty strings, Windows reserved names, and leading character rules
- Profile name requirements documentation in CONFIG.md and README.md

### Removed
- Custom `_PROFILE_PATTERN` regex - replaced by lib_layered_config's built-in validation

## [1.2.0] - 2026-01-30

### Added
- **Attachment security settings** for email configuration (`[email.attachments]` section in `50-mail.toml`)
  - `allowed_extensions` / `blocked_extensions` - whitelist/blacklist file extensions
  - `allowed_directories` / `blocked_directories` - whitelist/blacklist attachment source directories
  - `max_size_bytes` - maximum attachment file size (default 25 MiB, 0 to disable)
  - `allow_symlinks` - whether symbolic links are permitted (default false)
  - `raise_on_security_violation` - raise or skip on violations (default true)
- New `EmailConfig` fields for attachment security with Pydantic validators
- `load_email_config_from_dict()` now flattens nested `[email.attachments]` section

### Changed
- Bumped `btx_lib_mail` dependency from `>=1.2.1` to `>=1.3.0` for attachment security features

## [1.1.2] - 2026-01-28

### Fixed
- Coverage SQLite "database is locked" errors on Python 3.14 free-threaded builds and network mounts (SMB/NFS)
- Removed bogus `COVERAGE_NO_SQL=1` environment variable from `scripts/test.py` (not a real coverage.py setting)
- CI workflow now sets `COVERAGE_FILE` to `runner.temp` so coverage always writes to local disk
- **Import-linter was a silent no-op** in `make test` / `make push` - `python -m importlinter.cli lint` silently exits 0 without checking; replaced with `lint-imports` (the working console entry point)
- CI/local parameter mismatches: ruff now targets `.` (not hardcoded `src tests notebooks`), pytest uses `python -m pytest` with `--cov=src/$PACKAGE_MODULE`, `--cov-fail-under=90`, and `-vv` matching local runs
- `scripts/test.py` bandit source path now reads `src-path` from `[tool.scripts.test]` instead of hardcoding `Path("src")`
- `scripts/test.py` module-level `_default_env` now rebuilt with configured `src_path` before running checks
- `run_slow_tests()` now reads pytest verbosity from `[tool.scripts.test].pytest-verbosity` instead of hardcoding `"-vv"`

### Changed
- **pyproject.toml as single source of truth**: CI workflow extracts all tool configuration (src-path, pytest-verbosity, coverage-report-file, fail_under, bandit skips) from `pyproject.toml` via metadata step - workflow is portable across projects without editing
- `scripts/test.py` removed module-level `PACKAGE_SRC` constant; bandit source path computed from `config.src_path` inside the functions that need it
- `make push` now accepts an unquoted message as trailing words (e.g. `make push fix typo in readme`); commit message format is `<version> - <message>`, defaulting to `<version> - chores` when no message is given
- Removed interactive commit-message prompt from `push.py` - message is either provided via CLI args / `COMMIT_MESSAGE` env var, or defaults to `"chores"`

### Added
- `pytest_configure` hook in `tests/conftest.py` that redirects coverage data to `tempfile.gettempdir()` and purges stale SQLite journal files before each run

## [1.1.1] - 2026-01-28

### Fixed
- CLAUDE.md: replaced stale package name `bitranox_template_cli_app_config_log_mail` with `soundtouch_watchdog` throughout
- Brittle SMTP mock assertions in `test_cli.py` now use structured `call_args` attributes instead of `str()` coercion
- Stale docstring in `__init__conf__.py` claiming "adapters/platform layer" - corrected to "Package-level metadata module"
- Weak OR assertion in `test_cli.py` for SMTP host display - replaced with two independent assertions
- Removed stale `# type: ignore[reportUnknownVariableType]` from `sender.py` (`btx_lib_mail.ConfMail` now has proper type annotations)
- Late function-body imports in `adapters/cli/commands/config.py` moved to module-level for consistency

### Removed
- Dead code: unused `_format_value()` and `_format_source()` wrappers in `adapters/config/display.py`

### Added
- `__all__` to `__init__conf__.py` listing all public symbols
- `tests/test_enums.py` with parametrized tests for `OutputFormat` and `DeployTarget`
- Expanded `tests/test_behaviors.py` with return type, constant value, and constant-usage checks
- Python 3.14 classifier in `pyproject.toml`
- Codecov upload step in CI workflow (gated to `ubuntu-latest` + `3.13`)
- Edge-case tests for `parse_override`: bare `=value`, bare `=`, and CLI `--set ""` empty string
- Duplication-tracking comments for CI metadata extraction scripts

### Changed
- `tests/test_display.py` rewritten to test `_format_raw_value` and `_format_source_line` directly (replacing dead wrapper tests)

## [1.1.0] - 2026-01-27

### Changed
- Replaced `MockConfig` in-memory adapter with real `Config` objects in all tests (`config_factory` / `inject_config` fixtures)
- Replaced `MagicMock` Config objects in CLI email tests with real `Config` instances
- Unified test names to BDD-style `test_when_<condition>_<behavior>` pattern in `test_cli.py`
- Email integration tests now load configuration via `lib_layered_config` instead of dedicated `TEST_SMTP_SERVER` / `TEST_EMAIL_ADDRESS` environment variables

### Added
- Cache effectiveness tests for `get_config()` and `get_default_config_path()` LRU caches (`tests/test_cache_effectiveness.py`)
- Callable Protocol definitions in `application/ports.py` for all adapter functions, with static conformance assertions and `tests/test_ports.py`
- `ExitCode` IntEnum (`adapters/cli/exit_codes.py`) with POSIX-conventional exit codes for all CLI error paths
- `logdemo` and `config-generate-examples` CLI commands
- `--set SECTION.KEY=VALUE` repeatable CLI option for runtime configuration overrides (`adapters.config.overrides` module)
- Unit tests for config overrides and display module (sensitive key matching, redaction, nested rendering)

### Removed
- Dead code: `raise_intentional_failure()`, `noop_main()`, `cli_main()`, duplicate `cli_session` orchestration, catch-log-reraise in `send_email()`
- Replaced dead `ConfigPort`/`EmailPort` protocol classes with callable Protocol definitions

### Fixed
- POSIX-conventional exit codes across all CLI error paths (replacing hardcoded `SystemExit(1)`)
- Sensitive value redaction: word-boundary matching to avoid false positives, nested dict/list redaction, TOML sub-section rendering
- Email validation: reject bogus addresses (`@`, `user@`, `@domain`); IPv6 SMTP host support; credential construction
- Profile name validation against path traversal
- Security: list-based subprocess calls in scripts, sensitive env-var redaction in test output, stale CVE exclusion cleanup
- Documentation: wrong project name references, truncated CLI command names, stale import paths, wrong layer descriptions
- CI: `actions/download-artifact` version mismatch, stale `codecov.yml` ignore patterns
- Unified `__main__.py` and `adapters/cli/main.py` error handling via delegation

### Changed
- Precompile all regex patterns in `scripts/` as module-level constants for consistent compilation
- **LIBRARIES**: Replace custom redaction/validation with `lib_layered_config` redaction API and `btx_lib_mail` validators; bump both libraries
- **LIBRARIES**: Replace stdlib `json` with `orjson`; replace `urllib` with `httpx` in scripts
- **ARCHITECTURE**: Purified domain layer - `emit_greeting()` renamed to `build_greeting()` (returns `str`, no I/O); decoupled `display.py` from Click
- **DATA ARCHITECTURE**: Consolidated `EmailConfig` into single Pydantic `BaseModel` (eliminated dataclass conversion chain)

## [1.0.0] - 2026-01-15

### Added
- Slow integration test infrastructure (`make test-slow`, `@pytest.mark.slow` marker)
- `pydantic>=2.0.0` dependency for boundary validation
- `CLIContext` dataclass replacing untyped `ctx.obj` dict
- Pydantic models: `EmailSectionModel`, `LoggingConfigModel`
- `application/ports.py` with Protocol definitions; `composition/__init__.py` wiring layer

### Changed
- **BREAKING**: Full Clean Architecture refactoring into explicit layer directories (`domain/`, `application/`, `adapters/`, `composition/`)
- CLI restructured from monolithic `cli.py` into focused `cli/` package with single-responsibility modules
- Type hints modernized to Python 3.10+ style
- Removed backward compatibility re-exports; tests import from canonical module paths
- `import-linter` contracts enforce layer dependency direction
- `make test` excludes slow tests by default

## [0.2.5] - 2026-01-01

### Changed
- Bumped `lib_log_rich` to >=6.1.0 and `lib_layered_config` to >=5.2.0

## [0.2.4] - 2025-12-27

### Fixed
- Intermittent test failures on Windows when parsing JSON config output (switched to `result.stdout`)

## [0.2.3] - 2025-12-15

### Changed
- Lowered minimum Python version from 3.13 to 3.10; expanded CI matrix accordingly

## [0.2.2] - 2025-12-15

### Added
- Global `--profile` option for profile-specific configuration across all commands

### Changed
- **BREAKING**: Configuration loaded once in root CLI command and stored in Click context for subcommands
- Subcommand `--profile` options act as overrides that reload config when specified

## [0.2.0] - 2025-12-07

### Added
- `--profile` option for `config` and `config-deploy` commands
- `OutputFormat` and `DeployTarget` enums for type-safe CLI options
- LRU caching for `get_config()` (maxsize=4) and `get_default_config_path()`

### Fixed
- UTF-8 encoding issues in subprocess calls across different locales

## [0.1.0] - 2025-12-07

### Added
- Email sending via `btx-lib-mail` integration: `send-email` and `send-notification` CLI commands
- Email configuration support with `EmailConfig` dataclass and validation
- Real SMTP integration tests using `.env` configuration

## [0.0.1] - 2025-11-11
- Bootstrap
