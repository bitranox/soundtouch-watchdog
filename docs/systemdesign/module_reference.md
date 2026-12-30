# soundtouch-watchdog: architecture

> Architecture level only: why, and how the parts fit. The code owns how each part works; the
> commands are in docs/usage.md, the settings in CONFIG.md, the install in INSTALL.md.

## Context

soundtouch-watchdog watches Bose SoundTouch speakers that were moved off the Bose cloud onto a
self-hosted AfterTouch service, and tells the owner when something breaks: presets that vanish,
stations that went off the air, a speaker that slipped back to the cloud, a clock reset by a power
cut, a speaker stuck in setup. It runs on Linux as a long-running `serve` process (a systemd
service or a compose container) beside the service. It reads the AfterTouch service and every
speaker over HTTP, fetches the start of every preset's stream, and reaches the speakers over ssh
for the clock repair and the Wi-Fi sampler. It keeps its memory in a JSON state file, the settings
changed at run time in a second one and its Wi-Fi samples in an SQLite file, and it reaches the
owner by email, by ntfy push and through a dead-man heartbeat ping. Other programs on the host ask
it for its status over a Unix socket and may change there which messages it sends, in which language,
and when the Wi-Fi report is due. It reads its settings through lib_layered_config (packaged defaults, app, host and
user files, `.env`, the environment, `--set`). Out of the box it only reads; the preset, clock and
POWER-press repairs are opt-in.

## Components

The layers are enforced by import-linter contracts in `pyproject.toml`: composition, then adapters,
then application, then domain, which imports no other layer and writes no markup.

| Component                                                                      | Responsibility (one line)                                                                        |
|--------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------|
| `entry.py`, `__main__.py`                                                      | Console script and `python -m` entry: wire the production services, then run the CLI             |
| `composition/`                                                                 | Composition root: build the real adapters (or the in-memory doubles) behind every port           |
| `domain/{readings,classify,findings,observe}`                                  | What one pass reads, the findings one reading shows, and which alert keys it can speak for       |
| `domain/{locations,streams,registry}`                                          | Decode the three preset location forms, judge a stream's first bytes, judge the radio registry   |
| `domain/{watch,baseline,policy,accept}`                                        | Memory between passes: last-known-good, a streak per alert key, the fold, what `accept` takes    |
| `domain/{digest,mail_document,mail_text,self_report}`                          | Compose each message as a markup-free document and render the plain text every notifier sends    |
| `domain/{routing,floor,notify,message_part}`                                   | Which notifier carries which part, the hourly floor per notifier, and each notifier's health     |
| `domain/{spoken,spoken_message}.py`                                            | Recognise a finished English sentence by its template and say it in the language that is set     |
| `domain/changeable.py`                                                         | The closed list of settings that can be changed at run time, and what each accepts               |
| `domain/{repair,short_repair,repair_choice}`                                   | Plan the preset repair of one account, or say why there is none, and choose the one to make      |
| `domain/{account_view,presence,account_repair,account_report}`                 | What preset repairs remember between passes (quiet period, windows, latch) and their report      |
| `domain/{clock_repair,clock_report}`                                           | Plan and judge the clock repair over ssh, and its report                                         |
| `domain/ahead_note.py`                                                         | How long a repair, a press or a view has held something while the host's clock was wrong         |
| `domain/{wedge_choice,wedge_repair,wedge_notes,wedge_report}`                  | Choose, judge, note and report the POWER press of a speaker stuck in setup                       |
| `domain/wedge_watch.py`, `application/wedge_look.py`                           | Look at the speakers between the passes, and ask for a press once one was stuck long enough      |
| `domain/wifi.py`                                                               | Pure Wi-Fi rules: the probe command, reading `iw` output, one sample, the set of Wi-Fi speakers  |
| `domain/{wifi_report,wifi_fold,wifi_report_due,wifi_report_window}.py`         | The daily Wi-Fi report: its records, the fold of samples into them, when it is owed, which days  |
| `domain/wifi_pace.py`                                                          | How long each stored sample stands for, read off the gaps; how far around the days to read       |
| `domain/wifi_history.py`                                                       | One pass over the samples of a day, week or month into the buckets a page draws                  |
| `domain/wifi_link.py`                                                          | When a speaker's last hour of samples makes a bad Wi-Fi link, and which open ones still count    |
| `domain/{wifi_report_text,wifi_report_message}.py`, `domain/access_point.py`   | The report as text and as a message; which neighbour owns a radio                                |
| `domain/{errors,enums,text,shell,repair_types,repair_message}`                 | Shared values: typed errors, enums, cleaning of reported text, how a command ended               |
| `application/{ports,install_ports}.py`                                         | The ports every use case acts through, as `Protocol` classes                                     |
| `application/{watch_pass,site,check,state}.py`                                 | One pass: read the site, classify, fold and save under the state lock; `check` reads only        |
| `application/{serve,delivery,floor_gate,pass_guard}.py`                        | The serve loop: schedule passes, deliver through every notifier, apply floors and deadlines      |
| `application/{account_repair,clock_repair,wedge_repair,repair_budget}.py`      | The repair steps a pass runs under the state lock, each inside its own time budget               |
| `application/confirm_clock.py`                                                 | How much of each alert's confirm hold is left, in the time that passed, however the clock is set |
| `application/{accept,repair_command,repair_reset,release_speaker}.py`          | The owner's commands that write the state file, under the same lock and deadline as a pass       |
| `application/{wifi_report,wifi_preview}.py`                                    | Build the Wi-Fi report from the store and the network; the made-up ones `mail-preview` shows     |
| `application/wifi_report_retry.py`                                             | Which notifier may be sent the Wi-Fi report now, after a send or a build that failed             |
| `application/{sampler,wifi_set}.py`                                            | The Wi-Fi sampler thread and the set of Wi-Fi speakers each pass records                         |
| `application/wifi_link.py`                                                     | Reads that hour for each pass; a store that cannot be read is a warning an hour, no failure      |
| `application/{live_status,wifi_view}.py`                                       | What a page may know: the last pass as a snapshot, and the Wi-Fi links now and over time         |
| `application/{change_settings,settings_store,settings_feed}.py`                | Tell and change those settings for every way in, the port that keeps them, how `serve` follows   |
| `application/{self_check,install_service,install_refusals,install_verdict}.py` | `self-check`, and `install-service` with its refusals and its verdict on the started unit        |
| `application/{systemd_unit,unit_status}.py`                                    | Render the unit and its configuration drop-in; read what systemd says about the unit             |
| `application/{alert_trial,mail_preview}.py`                                    | `test-alert` through each notifier, and every kind of message composed from sample data          |
| `adapters/aftertouch/`                                                         | Read the AfterTouch service's ungated HTTP endpoints; send the preset adopt a repair makes       |
| `adapters/speaker/`                                                            | A speaker's local HTTP API (read, POWER key, store a preset) and ssh to it (clock, Wi-Fi probe)  |
| `adapters/stream/`                                                             | Probe a station stream URL: fetch its first bytes, follow a playlist one level                   |
| `adapters/state/`                                                              | The state file and the settings file: schema, atomic save, OS lock, a probe of the write rights  |
| `adapters/store/`                                                              | The SQLite database of Wi-Fi samples and the set of Wi-Fi speakers, with its migrations          |
| `adapters/access_points.py`                                                    | Name access points from the host's neighbour table and the name service                          |
| `adapters/wifi_words.py`                                                       | The word each Wi-Fi state has in JSON, for the report and the status socket                      |
| `adapters/api/`                                                                | The status socket: its protocol (docs/protocol.md), the answers and the Unix socket server       |
| `adapters/languages/`                                                          | The translations, one file per language: English template to translated text                     |
| `adapters/notifiers/`                                                          | The email notifier (plain text and HTML) and the ntfy notifier, behind the `Notifier` port       |
| `adapters/email/`                                                              | SMTP sending through btx_lib_mail and the `[email]` section as its configuration                 |
| `adapters/heartbeat.py`                                                        | The dead-man ping to a monitoring service, its URL treated as a secret                           |
| `adapters/{deadline_transport,http_body,http_post}.py`                         | HTTP plumbing: one overall deadline per request, capped body reads, what a write's answer says   |
| `adapters/{process,signals,site_access,user_name}.py`                          | Bounded argv-only processes, a lock-free stop signal, the clients of one pass, the caller's name |
| `adapters/systemd/`                                                            | The host side of `install-service`: systemctl, systemd-run, the user database, the unit files    |
| `adapters/config/`                                                             | Layered configuration: load, deploy, display, `--set`, and the `[watchdog]` settings model       |
| `adapters/logging/`                                                            | Start lib_log_rich once from the `[lib_log_rich]` section and the `LOG_*` variables              |
| `adapters/cli/`                                                                | The rich-click commands, their human and `--json` output, refusals and exit codes                |
| `adapters/memory/`                                                             | In-memory doubles of every port, including a fake site served over a mock HTTP transport         |

## Data flow

```mermaid
graph LR
    CFG["Configuration: files, .env, environment, --set"] --> CLI["adapters/cli"]
    CLI --> LOOP["serve loop"]
    LOOP --> PASS["watched pass, under the state lock"]
    AT["AfterTouch service (HTTP)"] --> READ["read the site"]
    SPK["Speakers (HTTP)"] --> READ
    STR["Station streams"] -->|station pass| READ
    PASS --> READ
    READ --> CLS["classify and observe"]
    CLS --> FOLD["alert policy: streaks, confirm hold"]
    STATE[("state file")] <--> FOLD
    FOLD --> REP["repair steps (opt-in)"]
    REP -->|adopt a preset| AT
    REP -->|POWER key, store a preset| SPK
    REP -->|set the clock| SSH["Speakers (ssh)"]
    FOLD --> MSG["compose, route, hourly floor"]
    MSG --> SAY["translate into the language that is set"]
    SAY --> NOT["notifiers: email, ntfy"]
    NOT --> OWNER["Owner"]
    LOOP -->|after a delivered pass| HB["heartbeat ping"]
    PASS -->|Wi-Fi set| DB[("SQLite: Wi-Fi samples and set")]
    LOOP --> SMP["Wi-Fi sampler thread"]
    SSH -->|iw link and station dump| SMP
    DB --> SMP
    DB -->|last hour| PASS
    DB -->|daily Wi-Fi report| MSG
    NET["This host's neighbour table and the name service"] -->|access point names| MSG
    NET -->|access point names| API
    SMP --> DB
    LOOP -->|a snapshot after each pass| API["status socket"]
    DB --> API
    API --> PAGE["another program on the host"]
    API -->|a changed setting| SET[("settings file")]
    CLI -->|a changed setting| SET
    SET -->|before each pass| LOOP
```

## Key decisions

- **Decision:** read-only by default; each repair is a separate opt-in that starts as a dry run,
  and a pass makes at most one preset repair and one POWER press. **Why:** one wrong write spreads
  to every speaker of an account through the service's preset sharing, and POWER is a toggle.
  **Trade-off:** out of the box the owner makes every fix the alert names.
- **Decision:** the reference is the service's own copy of each account's presets plus a
  last-known-good per speaker, never a hand-kept list. **Why:** the service's copy needs no
  upkeep, and only a remembered healthy speaker reveals a button both sides lost.
  **Trade-off:** a deliberate delete in the player reads as such a loss and alerts until the owner
  runs `accept`.
- **Decision:** the expected speakers are the service's device list plus every speaker with a
  last-known-good. **Why:** a speaker an upgrade drops from the list is the case the product
  exists for; it is still read at its last known address. **Trade-off:** retiring a speaker takes
  an explicit `accept`.
- **Decision:** classification is stateless; streaks, thresholds, the confirm hold and cooldowns
  belong to the alert policy, and a missing finding clears a key only where the reading could
  observe it. **Why:** a speaker that did not answer is not "not short"; reading it so would reset
  a real fault's streak every time the speaker also dropped off. **Trade-off:** an alert goes out
  only after its streak and its hold, later than the first bad reading.
- **Decision:** a pass holds the state lock from its first read to its save; messages are sent
  outside the lock and the delivery is recorded under the lock taken again, over the state as it
  is then. **Why:** a slow notifier must not keep `accept` waiting, and an `accept` between the
  pass and the record must keep what it changed. **Trade-off:** a delivery records only marks,
  never the pass's own keys, so the recording step must re-load and merge.
- **Decision:** only `serve` creates the state file; every other writer refuses a missing file or
  one another user owns, before it takes the lock. **Why:** a command run as another user (root
  through sudo) would leave a file or lock `serve` can no longer open. **Trade-off:** every command
  that writes the state must run as `serve`'s user, which `install-service` sets up.
- **Decision:** a pass that runs past its wall-clock deadline ends the process with exit 70, after
  dumping every thread's traceback; the deadline counts working time, never lock waits. **Why:** a
  name lookup is outside every HTTP timeout, and a service manager restarts a process that exited,
  never one that hangs. **Trade-off:** a hang costs a restart. The log keeps
  the tracebacks, and the start message tells the gap only at `start = "always"` or once the gap counts
  as an outage.
- **Decision:** delivered means at least one notifier took the message, and every notifier is tried
  every time with no retry inside a delivery (what rode with a refused Wi-Fi report is another
  message, see below). **Why:** a notifier's health is learnt only by
  sending through it; one that keeps failing becomes a `notifier-failing` finding sent through the
  others. **Trade-off:** the next pass, not a retry loop, sends what is still due.
- **Decision:** a message that reached at least one of a notifier's recipients is delivered
  (`SendOutcome.delivered`), and only a warning in the log says who is missing. **Why:** sent again
  until everybody took it, it would reach the others with every pass, for ever where an address is
  wrong. **Trade-off:** a recipient refused for a passing reason gets the alert only with its next
  reminder, and that day's Wi-Fi report not at all.
- **Decision:** a notifier that refuses a message with the Wi-Fi report is sent the rest of it without
  the report in the same pass, inside what the first send left of its budget. **Why:** an alert is
  settled for every notifier once one took it, so a refusal answered with the next pass would cost the
  refusing one the alert. **Trade-off:** after a send that used its whole budget or that may have
  arrived (`SendOutcome.may_have_arrived`) there is no second one, so an alert
  another notifier took then comes only with a reminder that goes out without the report.
- **Decision:** the notifier's next message goes without the report as well, and the report is tried
  again at most once per `min_interval_s`, kept in memory only. **Why:** the report rides with the
  alerts, and each try can take the notifier's whole budget. **Trade-off:** a mail server that was only
  away delays the report by up to that interval, and a restart sends it once more to one that
  delivered it but lost the answer.
- **Decision:** the refusals of the samples store are one tuple beside the errors
  (`WIFI_STORE_REFUSALS`), caught by the reporter in `serve` and by `wifi report` alike, and a row
  with a value its column cannot mean is one of them. **Why:** a refusal missing in one of the two
  would end as a crash there, in `serve` with the pass and its alerts. **Trade-off:** one damaged row
  costs the reports of every day whose window holds it.
- **Decision:** a report that still cannot be made an hour after the first try is told by a short note
  in its place (`ReportNotMade`), once per report day, by the same switch and the same exemption from
  the hourly floor; it settles nothing. **Why:** without a word the missing report says something
  untrue: at `on_error` that nothing was wrong, at `always` that the watchdog is dead. A database
  locked for a moment is not worth a message. **Trade-off:** that it was told is kept in memory only, so a restart can repeat it, and a `serve` that
  restarts more often than hourly never tells it.
- **Decision:** the report tells a speaker outside the Wi-Fi set (`SpeakerReport.left`) after all
  others and leaves it out of the subject and the preview. **Why:** its missing samples are the
  owner's doing, not trouble, while one that is only off is still in the set. **Trade-off:** one
  that dropped out of the set by mistake shows in the page and the text only.
- **Decision:** each notifier has an hourly floor for the start message and another for every other
  message but the daily Wi-Fi report, which the day kept in the state limits to one a day; a held
  message's parts stay owed in the state. **Why:** a fault that loops or a service
  restarted every minute must not turn into a message every pass. **Trade-off:** a message can wait
  up to the floor's interval; what it carried goes out with the next one, if still true.
- **Decision:** each notifier has a level for each message (`always`, `on_error`, `never`), and
  `on_error` is the default. **Why:** a message that tells of nothing wrong asks nothing of
  its reader, and many of them hide the one that does. **Trade-off:** a repair that worked is told by the log only, and
  a notifier that stopped working is noticed only when a message is due; `test-alert` checks
  it at any time.
- **Decision:** a message is a markup-free document in the domain; plain text is the reference
  every notifier sends, and only the email notifier renders HTML (tables with inline styles, no
  image, font or script). **Why:** one source for both forms, and mail apps are not browsers.
  **Trade-off:** the HTML is limited to what the weakest mail app renders.
- **Decision:** every HTTP request runs under one overall deadline enforced at the socket, and every
  body is read capped, chunk by chunk, unencoded. **Why:** httpx's timeouts restart on every byte,
  so a peer that trickles its headers or body would hold a pass for as long as it liked.
  **Trade-off:** every HTTP adapter is built on the watchdog's own deadline-aware network backend
  under httpx's transport, not on a plain httpx client.
- **Decision:** every write (an adopt, a preset store, a POWER press) maps its answer by one rule
  onto "sent nothing", "refused" or "may have acted", and a repair saves a write-ahead record before
  it writes. **Why:** a repair must never report a write as harmless that the far end may have
  taken, and a process killed mid-write must leave a trace. **Trade-off:** a preset repair that
  did not hold or was interrupted latches automatic repair off until a person runs `repair-reset`.
- **Decision:** no repair is verified inside the run that made it; the next regular pass judges it,
  and the preset repair waits until the account stood unchanged for a quiet period. **Why:** a
  deliberate delete in the player reaches the service's copy seconds before every speaker and
  reads exactly like the fault a repair puts right. **Trade-off:** a repair acts and is reported
  later than the first faulty reading.
- **Decision:** `install-service` is a command, not a documented unit file: it writes the unit and
  a configuration drop-in, then runs `self-check` as a transient service with the unit's own
  user, group and sandbox before and after the start. **Why:** run identity and file modes must be
  explicit, and only a check run as the target user, in the same sandbox, meets what `serve`
  will meet. **Trade-off:** it needs root and a systemd recent enough for the sandbox properties.
- **Decision:** every process runs argv-only and bounded; ssh to a speaker learns its host key on
  first contact into a `known_hosts` beside the state file, and first contacts run one at a time.
  **Why:** no shell may interpret a speaker address or a configured word, and concurrent appends
  to the one `known_hosts` are argued safe, not measured. **Trade-off:** one serial login per new
  speaker, `ssh-rsa` re-enabled for the speakers' old OpenSSH, and a changed host key stops ssh to
  that speaker until the owner removes the old key.
- **Decision:** Wi-Fi samples live in their own SQLite file beside the state file, one row per
  speaker and wall-clock grid minute, written by a sampler thread inside `serve`. **Why:** a
  missing row on the grid is a gap without ambiguity, retention is a delete, and ad-hoc questions
  are plain SQL queries. **Trade-off:** a schema with numbered migrations to maintain.
- **Decision:** a bad Wi-Fi link is judged from the last hour of stored samples, in minutes, not from a
  streak of passes, and its alert holds the same speaker's `unreachable` one back. **Why:** a link that drops
  every few minutes answers some passes and so never makes a streak, and one fault should be one alert.
  **Trade-off:** the hold needs three ways out (a pass that cannot find the link bad, an alert already owed,
  a notifier that mutes `wifi-link`), or a dead speaker could go untold.
- **Decision:** other programs ask the running `serve` over a Unix socket, one line of JSON each way,
  and import nothing of the watchdog. **Why:** a caller needs no right to the watchdog's
  files, nor its version or dependencies, and the socket's mode says who may ask. **Trade-off:** a
  versioned protocol to keep, and a page shows nothing while `serve` is down.
- **Decision:** the loop hands the socket an immutable snapshot after each pass; an answer takes
  neither the state lock nor the state file, and a socket that cannot open is a warning. **Why:** a
  caller that hangs or floods must not delay a pass. **Trade-off:** the status is as old as the
  last pass.
- **Decision:** a setting from a closed list changed at run time wins over the configuration until it is
  reset, and whoever may open the socket may change it without a login. **Why:** a page can offer the
  switch without a right to the owner's files, which stay as written; the list holds nothing that names a
  recipient, holds a secret or acts on a speaker. **Trade-off:** an edit of the files has no effect on a
  changed setting, a caller can silence the alerts unless `change_settings` is off, and a repair nobody
  would hear of pauses.
- **Decision:** text a speaker or the service reported is cleaned of control and format characters
  before it joins a message, and again at the terminal sink; an account is shown by its ending and
  every URL in an error is cut to its host. **Why:** a message may go to a public ntfy topic, and
  a name can forge a line or rewrite a terminal. **Trade-off:** a message never quotes a raw URL
  or a full account id.
- **Decision:** a message is composed, stored and logged in English, and translated in one place just
  before it is sent, by recognising each finished sentence. **Why:** state files, the log and the
  status socket stay in one language whatever is set, and a rolled back version can still read them.
  **Trade-off:** a reworded English sentence needs its entry in every language file, and one without
  an entry is sent in English.
- **Decision:** the in-memory adapters live in `src/`, not in the test tree. **Why:** tests and
  consumers import the same doubles through the same package paths, under the same layer rules.
  **Trade-off:** the installed package carries test-support code.
