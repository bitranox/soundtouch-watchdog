---
name: soundtouch-watchdog
description: Use when Bose SoundTouch speakers already run on a self-hosted AfterTouch service and need watching - installing or configuring soundtouch-watchdog (systemd install-service or Docker Compose), email or ntfy alerts and a dead-man heartbeat, reading an alert such as short, account-short, disagrees, wedged, unreachable, wifi-link, fell-off, clock-reset or station-dead, the daily Wi-Fi report (signal, dropouts, `wifi report`), accepting a deliberate preset change, switching on the preset, wedge or clock repair, a speaker listed under "repair held", repair latched off, a status page or other program that needs the speakers' state, or a watchdog command that exits 75 or 78.
---

# Watching de-clouded SoundTouch speakers with soundtouch-watchdog

> This repo is itself a Claude Code plugin/marketplace. Install this skill in any
> project with `/plugin marketplace add bitranox/soundtouch-watchdog` then
> `/plugin install soundtouch-watchdog`.

`soundtouch-watchdog` watches Bose SoundTouch speakers that already run on a self-hosted
AfterTouch service and alerts by email, ntfy or both when presets, stations, clocks or the
migration break. Getting speakers onto AfterTouch in the first place is the job of the
`soundtouch-decloud` skill, not this one.

When a detail is not here, ask the tool: `soundtouch-watchdog --help`,
`soundtouch-watchdog <command> --help` (each lists its exit codes), and
`soundtouch-watchdog config --section watchdog`, which shows every key, its value in the files or
the environment and where it came from (`settings list` shows what was changed without a file).
Never invent a configuration key: a `[watchdog]` key that does not exist is refused
(exit 78), not ignored. The two manuals this skill names are
[INSTALL.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md) and
[CONFIG.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md); the
example files are in
[docs/examples](https://github.com/bitranox/soundtouch-watchdog/tree/main/docs/examples).

## Three rules that decide the outcome

**Run every command that touches the state as the user `serve` runs as, never as root.**
That is `accept`, `self-check`, `repair`, `repair-reset`, `release-speaker`, `settings` and `wifi report`. As
root (a plain `sudo`) they exit 78 and change nothing, since the state file belongs to the service user. A
`serve` started by hand through `sudo` does the harm. Nothing refuses it, and it leaves root-owned
files in the state directory, so the service then exits 78. On the systemd route
`sudo -u soundtouch-watchdog` runs a command as that user, for example
`sudo -u soundtouch-watchdog soundtouch-watchdog self-check`; the state directory there is
`/var/lib/soundtouch-watchdog` (`/var/lib/<unit name without .service>`), and every file in it
belongs to the run user. Only `install-service` runs as root. `test-alert`, `check` and
`mail-preview` change no state and run as any user who can read the configuration: on route A
that is the run user too, since your own login cannot read the `0640` `config.toml`.

To give root-owned files back on route A, end the `serve` started by hand first, then:

```bash
sudo systemctl stop soundtouch-watchdog.service
sudo chown -R soundtouch-watchdog:soundtouch-watchdog /var/lib/soundtouch-watchdog
sudo systemctl start soundtouch-watchdog.service
```

**Out of the box it never writes.** Every alert says what is wrong and what fixes it, and the
owner makes the fix. The four repairs are opt-in and each starts as a dry run (see "Repairs").

**The first run should be a good one.** See "Make the first run a good one" before the first
`serve`.

## Install: pick the route

It runs on Linux only and needs Python 3.15 (uv downloads it: every install line passes
`--python 3.15`). There is no Windows or macOS install and no Windows service. A Windows or Mac
owner runs it on a small Linux box or on a Linux Docker host. Route B also works in Docker Desktop
for Windows, but only while a user is signed in: signing out stops it, and Docker Desktop does not
start by itself unless its start-at-sign-in setting is turned on (INSTALL.md, "Docker Desktop for
Windows"). Offer it only when there is no Linux host, and with the heartbeat set up.

| The host                                            | Route                                                       |
|-----------------------------------------------------|-------------------------------------------------------------|
| Linux with systemd 242 or newer                     | A: `install-service` (the primary route)                    |
| Linux without systemd, a NAS, a Docker host         | B: the Docker Compose example, `docs/examples/compose.yaml` |
| Windows or macOS (for example AfterTouch in Docker) | A on a small Linux box, or B on a Linux Docker host         |

Route B needs Docker Compose v2.23.1 or newer. Use route A for the clock repair and for Wi-Fi
sampling (`[watchdog.wifi] enabled`): both run ssh, and the container has no ssh client, so
`self-check` reports `ssh-missing` and every Wi-Fi check fails. The clock repair also needs `ip`,
which the container lacks too.

**Route A (systemd), in order.** The full walk-through is INSTALL.md, "Route A".

1. Install as root with every directory outside any home directory: the unit has
   `ProtectHome=tmpfs`, and `install-service` refuses (exit 78) an executable or Python under
   `/home` or `/root`.

   ```bash
   sudo env UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools \
     UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 \
     "$(command -v uv)" tool install --python 3.15 soundtouch-watchdog
   ```

2. Create the run user and group (`install-service` prints these lines and never runs them):

   ```bash
   sudo groupadd --system soundtouch-watchdog
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin --gid soundtouch-watchdog soundtouch-watchdog
   ```

3. Write `/etc/xdg/soundtouch-watchdog/config.toml` (the app layer), secrets included, owned
   `root:soundtouch-watchdog`, mode `0640`. The unit reads no environment file.
4. Refill every preset, then run `sudo -u soundtouch-watchdog soundtouch-watchdog check` until it
   exits 0 (why: "Make the first run a good one").
5. `sudo soundtouch-watchdog install-service --print` previews the unit and changes nothing.
6. `sudo soundtouch-watchdog install-service` (add `--wait 900` to wait for the first pass).
   "installed, not yet run (first pass pending)" is exit 0, not a failure: run `self-check` as
   the run user a few minutes later.
7. As the run user: `test-alert`, then `self-check` (both must exit 0).

**Running it (route A).** `serve` reads its configuration only when it starts, so after an edit run
`self-check` as the run user (it judges the files as they are now together with the changes
made without a file, not what the running `serve` loaded), then
`sudo systemctl restart soundtouch-watchdog.service`. Run `install-service` again instead (it
restarts the unit) when the edit changes how long a stop may take: `pass_deadline_s`, a timeout
or `max_parallel` in `[watchdog.timeouts]` (`email_budget_s`, which bounds a whole mail
delivery, included), ntfy's or the heartbeat's `timeout_s`, `[watchdog.service_manager]`,
`[watchdog.wifi] enabled` (on, a stop may take 30 s longer), or more speakers or streams
(`--speakers`, `--streams`). `[email] timeout` bounds one SMTP step inside that
budget, so it needs only the restart. Give `install-service` the options of the first install:
`systemctl cat soundtouch-watchdog.service` shows the run user, the global options such as
`--profile` and the site size it was made for. What `serve` printed, a
refusal included, is in `sudo journalctl -u soundtouch-watchdog.service -n 50`. After exit 78
systemd does not start it again: fix the cause, then restart it. After any other failure it comes
back within about a minute.

A second site on the same host needs its own `--profile` and `--unit-name`. A global option such as
`--profile` goes before the command, the command's own options after it:

```bash
sudo soundtouch-watchdog --profile site2 install-service \
  --user soundtouch-watchdog --group soundtouch-watchdog \
  --unit-name soundtouch-site2.service --speakers 12
```

**Route B (Compose).** Copy `docs/examples/compose.yaml` and
`docs/examples/soundtouch-watchdog.env.example` into a deployment directory outside the checkout
(INSTALL.md uses `/opt/soundtouch-watchdog`). Secrets go in `soundtouch-watchdog.env` (mode
`0600`), settings without secrets in `config/config.toml` (mode `0644`, the container runs as
UID 10001). Create the two external volumes `soundtouch-watchdog-state` and
`soundtouch-watchdog-uv-cache` and `chown` them to `10001:10001`, as INSTALL.md shows. Then,
in this order:

1. `sudo docker compose config -q` validates the files.
2. Refill every preset, then run
   `sudo docker compose run --rm soundtouch-watchdog uvx soundtouch-watchdog==<version> check`
   until it exits 0, before `serve` starts.
3. `sudo docker compose up -d --force-recreate` (`compose.yaml` sets the restart policy, so the
   container comes back by itself).

Run commands through `uvx` inside the container:
`sudo docker compose exec soundtouch-watchdog uvx soundtouch-watchdog==<version> self-check`,
where `<version>` is the one `compose.yaml` pins. Every other command (`test-alert`, `accept`,
`repair-reset`) runs the same way with its name in place of `self-check`. `service_url` must be an
address the container can reach. After an edit of either file, run the same
`up -d --force-recreate`; `serve`'s output is in `sudo docker compose logs`.

## Configure the site and the notifiers

The minimum is the AfterTouch URL and one notifier; `serve` refuses to start with none.

```toml
[watchdog]
service_url = "http://192.0.2.10:8000"   # AfterTouch as THIS host reaches it

[watchdog.ntfy]
topic = "replace-with-a-long-random-topic"
token = "replace-with-your-ntfy-token"

[email]
smtp_hosts = ["smtp.example.com:587"]
from_address = "watchdog@example.com"
recipients = ["you@example.com"]
smtp_username = "watchdog@example.com"
smtp_password = "replace-with-your-smtp-password"
```

- **A topic on a public ntfy server is readable by anyone who guesses it.** A short name such
  as `soundtouch` is a bad topic: choose a long random one. `token` (sent as a bearer token) only
  logs the watchdog in and does not make a public topic private. For that, reserve the topic in
  your ntfy account with no access for others, or run your own server with access control
  (`[watchdog.ntfy] server`, default `https://ntfy.sh`). Alerts name speakers and stations.
- **Prove delivery with `test-alert`**, not by waiting for a real fault: it sends one labelled
  test message through each notifier and says what each did. Exit 0: all took it. 1: a notifier
  failed, or the heartbeat did with `--heartbeat`, which also pings the heartbeat URL. 78: the
  configuration is wrong, so nothing was sent. `--notifier ntfy` tries one. It neither counts
  toward the hourly limit below nor is held back by it.
- **Dead-man heartbeat:** `[watchdog.heartbeat] secret_url` is fetched after every completed pass,
  so a service such as healthchecks.io notices when the watchdog stops or cannot alert.
- ntfy and the heartbeat ignore `HTTPS_PROXY`/`HTTP_PROXY`: a host that reaches the internet only
  through a proxy can alert by email only.
- **By default a message comes only when there is trouble to tell, or its end.** Each message has
  a level per notifier, in `[watchdog.messages.email]` and `[watchdog.messages.ntfy]`: `"always"`,
  `"on_error"` (only when it tells of something wrong; the default, but for the Wi-Fi report by
  ntfy, which is `"never"`) or `"never"`. `true` and `false` mean `"always"` and `"never"`. So by
  default there is no start message on the very first start or after a stop of an hour or less
  (`[watchdog.messages] start_outage_s`), no first-pass summary, no report of a repair that
  worked (the fault it repaired is not alerted either; only the log has both), and no Wi-Fi report
  when nothing was wrong. Other alerts, recoveries, and the reports of failed repairs and of dry
  runs are sent. A missing start or Wi-Fi mail alone is nothing to fix:
  `self-check` proves the watchdog (exit 78: `serve` refuses the configuration), `test-alert` the
  mail path, and `wifi report` prints the report. To get a message each time it is due, set its
  key to `"always"` (all keys: CONFIG.md, "Messages"):

  ```toml
  [watchdog.messages.email]
  start = "always"
  wifi_report = "always"
  ```

- **Mail and ntfy messages can be in another language:** `[watchdog.messages] language` is `"en"` (the
  default), `"de"`, `"es"`, `"fr"`, `"it"` or `"ru"`; any other word is exit 78. It is one setting for
  both, there is none per notifier or per recipient. The log, the command line and the status socket
  stay English, and so do names, commands and other programs' errors inside a message. A text or a
  label with no translation is sent in English and the log says how many there were: nothing to
  repair, worth an issue in the project's GitHub repository. To look at a language first, as a user who can read the
  configuration: `soundtouch-watchdog mail-preview --out DIR --language fr` writes one HTML page per
  kind of message and sends nothing. It creates `DIR`, which must be where that user may write.
  `test-alert`, and `mail-preview` without `--language`, use the language that is set now, also
  when it was changed with `settings set`. A user who cannot read the state directory gets the
  language of the configuration files instead, and a line on stderr that says so.

- Each notifier gets at most one message an hour (`[watchdog.alerts] min_interval_s`); what the
  floor holds back is sent later, not lost. The start message has an hourly floor of its own, so a
  restart does not delay an alert, and neither does the daily Wi-Fi report below. A start message
  held back is named in a later message.
- With `[watchdog.wifi] enabled` on, a daily Wi-Fi report is made from `report_at` (07:00 local
  time) on. By default it goes out by email only, and only when a speaker's badge is not `OK` for
  the day, or for an earlier day the report still covers and nobody was told of (that day's report
  was refused or could not be made); `wifi_report = "always"` sends it every day. It shows
  signal, dropouts, minutes on Wi-Fi without an answer, channels and access points per speaker,
  the ones in most trouble first.
  `OK` is a day with no dropout, a good or fair signal, fewer than 15 minutes each without an
  answer or on no Wi-Fi network, and fewer unknown minutes than `[watchdog.wifi]
  report_unknown_minutes` (120, from 15 to 720). Unknown are the minutes whose ssh login failed,
  whose check failed, or that have no sample, all three together. From that limit on, and always when
  they are more than half of the day, the badge is `NO LOGIN`, `CHECK FAILED` or `NO SAMPLES`,
  whichever took most of that time, unless a dropout, no answer or no network wins over it. For
  `NO LOGIN` look at the speaker's ssh login and host key; for `CHECK FAILED` at the error under
  "What happened": `iw` on the speaker, or no ssh program on the host. `NOT ON WI-FI` means that the
  speaker answered while its radio was on no network, `SIGNAL UNKNOWN` that no check of the day named
  a signal.
  `NOT MEASURED` is a speaker that is on the network cable, excluded, or
  gone from AfterTouch's device list. It stands last, with the day of its last sample, until that
  sample is older than the report's days, and never causes the mail: nothing to do, unless the
  speaker should be on Wi-Fi. The report names the day it is about: after an outage, a report sent
  before `report_at` is about the day before yesterday. A channel's share is one of all the days,
  so with time off Wi-Fi the shares add up to less than 100%. `wifi report` prints the report for
  any stored days, as the run user. An access point shown as `..1f` has no name the network gives:
  add it to `[watchdog.wifi.access_points]` (CONFIG.md, "The daily Wi-Fi report").
- The short message "no Wi-Fi report for <day>" goes, with the reason, to the notifiers that get
  the report, once for that day, when the report still cannot be made an hour after the first try:
  its samples are locked or damaged, or reading them takes too long. The watchdog keeps trying and
  sends the report if a later try works; alerts are not affected. Run `wifi report` as the run
  user to see whether it works by now. One damaged sample keeps every report away until it is
  older than the report's days (`report_days`, 7), so until then the message comes once a day, for
  each day's report.
- **A program that shows the speakers, such as a status page, asks the running `serve`** over a
  Unix socket, one JSON line per question: how the site stands, each speaker's Wi-Fi now, and its
  Wi-Fi over a day, week or month (Wi-Fi only with `[watchdog.wifi] enabled` on, which needs an ssh
  login on the speakers: CONFIG.md, "Wi-Fi sampling"). Nothing asked there reaches a speaker; it can
  change the mail settings of the next point. Asking for the state and the Wi-Fi now every 10
  seconds is fine, for a history once a minute. The questions and the fields of the answers are in
  [docs/protocol.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/protocol.md),
  recorded answers to test a reader with in `docs/examples/status-socket`.
  - Route A: it is on by default, at `/run/soundtouch-watchdog/api.sock` (`/run/<unit name without
    .service>/api.sock`). Root and the run user may ask. For another user, make a group, put that
    user and `soundtouch-watchdog` into it, name it in `config.toml`, and restart both programs (the
    commands: INSTALL.md, "Optional: let another program ask for the status"):

    ```toml
    [watchdog.api]
    group = "watchdog-readers"
    ```

  - No socket there while `serve` runs: `self-check` shows on its `status socket` line where it is
    configured to be, and the log says why there is none. "systemd made no runtime directory" means
    that the unit file has no `RuntimeDirectory=` line, as one written before an upgrade can: run
    `install-service` again.
  - Route B: there is none until `[watchdog.api] socket_path` in `config/config.toml` names a place
    UID 10001 can write to, such as `/var/lib/soundtouch-watchdog/api.sock`. The asking container
    mounts the volume `soundtouch-watchdog-state` and asks as root or UID 10001; it can then also
    change the watchdog's state. A group does not help there. The stock image has no
    ssh, so there are no Wi-Fi values.
- **Mail levels and the language can be changed while `serve` runs, by that program or by hand,
  without a file and without a restart:** the level of each message (`messages.email.alerts`,
  `messages.ntfy.start`), `messages.email.muted_kinds` and `messages.ntfy.muted_kinds`,
  `messages.updates`, `messages.language` and `wifi.report_at`. A change wins over `config.toml`, the
  environment and `--set` until it is reset, over a restart too, and `serve` takes it up before its next pass. As
  the run user:

  ```bash
  soundtouch-watchdog settings list                               # every one, and what was changed
  soundtouch-watchdog settings set messages.email.start always
  soundtouch-watchdog settings set messages.language de           # mail and ntfy from the next message on
  soundtouch-watchdog settings reset messages.email.start         # the files decide again
  ```

  - A message that stopped although the files say it is sent: run `settings list` first.
    `config` shows only the files and the environment; `self-check` has a line
    `changed settings:` while there are any.
  - To let the program see these settings and change none, set `change_settings = false` in
    `[watchdog.api]` and restart the service. It is `true` by default. Changes made before stay in
    force until they are reset, and `settings` works either way.
  - The preset repair and the POWER-press repair each pause while a changed level or muted kind
    leaves no one notifier with both its alert and the repair reports. The clock repair never
    pauses. `self-check` shows a pause and does not count it as a problem; `settings list` shows
    the change, and `settings reset <id>` lets the repair go on. While the preset repair is paused,
    `repair --speaker` refuses too, with `--dry-run` as well (exit 78), and names the setting to
    reset.
  - Recipients, the mail server, passwords and the switches of `[watchdog.repair]` can only be
    changed in the files.

## Make the first run a good one

The watchdog compares each speaker with the service's copy of its presets and with its
*last-known-good*, the last reading in which everything agreed. A last-known-good is taken only
from a complete, clean reading: the speaker answered, its radio source is READY, it is not wedged,
the service's copy was read, and nothing about it reached the owner.

That has two consequences for the first run:

- A speaker that is short against the service's copy alerts on the first pass and gets no
  last-known-good until it is fixed. With `first_pass_summary = "always"` in a notifier's
  messages table the watchdog sends a summary of what is held so far, until every speaker has one;
  by default it sends none.
- **A button gone from BOTH the speaker and the service before the first pass is never seen:**
  the two sides agree, and there is no earlier last-known-good to remember it.

So before the first `serve`: refill every preset the way it should be (in the AfterTouch player
or on the speaker), then run `soundtouch-watchdog check` until it exits 0 (`--stations` also
probes every stream). Already started on a broken site? Refill the presets; the next clean pass
of each speaker becomes its last-known-good. A button lost on both sides before the start stays
invisible until it is refilled.

## Read an alert and do the named fix

`check` prints the same findings once, read-only, except `wifi-link`, which only `serve` judges
(`wifi report` shows a speaker's dropouts). It exits 1 when any finding alerts, also when some
speaker did not answer (that is `unreachable`), and 2 when the service gave it no speaker at all or
the check itself failed.
A finding alerts only after it lasted its threshold and a five-minute recheck still finds it;
`unreachable` waits 18 passes (three hours), since a speaker off the Wi-Fi for a while looks dead.

| Finding                                                                | What it means                                                                                                    | What the owner does                                                                                         |
|------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------|
| `short`                                                                | a button the service's copy holds is missing on the speaker, or a button is gone from both since last-known-good | restore the preset, or "Keep ours" in the player; `accept` if it was deliberate                             |
| `account-short`                                                        | the service's copy lost a button the speaker still holds                                                         | restore the service's copy before a sync empties the speaker; deleted on purpose: "A station deleted" below |
| `disagrees`                                                            | the service's copy and the speaker hold different stations on a button                                           | settle each button in the player: "Keep ours" or "Take the speaker's"                                       |
| `wedged`                                                               | the speaker answers but is stuck in setup                                                                        | press POWER once, or switch on the wedge repair                                                             |
| `unreachable`                                                          | the speaker did not answer                                                                                       | check its power and network; retired: "A retired speaker" below                                             |
| `wifi-link`                                                            | more than 20 minutes of the last hour were lost on its Wi-Fi (needs Wi-Fi sampling)                              | check its power; move it or the access point, or use the network cable: "A bad Wi-Fi link" below            |
| `fell-off`                                                             | it points at Bose again, its radio is not ready, its account changed, or it left the device list                 | re-run the soundtouch-decloud step it names; `accept` an account move; retired: "A retired speaker" below   |
| `clock-reset`                                                          | the clock is far off (a power cut resets it; HTTPS stations then fail)                                           | switch on the clock repair (route A only, needs ssh to the speaker), or soundtouch-decloud's clock step     |
| `station-dead`                                                         | a preset's stream is gone or not audio (checked daily)                                                           | find the station's current stream (soundtouch-decloud `validate`)                                           |
| `service-down`, `no-speakers`, `registry-*`, `device-entry-unreadable` | the AfterTouch service or its configuration                                                                      | look at the AfterTouch container; check `service_url`                                                       |
| `notifier-failing`                                                     | the watchdog's own alerts cannot be delivered                                                                    | check that notifier's settings and server; `test-alert`                                                     |
| `unregistered`, `absolute-location`                                    | reported, never alerted                                                                                          | nothing needed                                                                                              |

**A bad Wi-Fi link: `wifi-link`.** Only with `[watchdog.wifi] enabled` on (off by default), since
it is judged from those samples. "31 of 57 Wi-Fi checks failed in the last hour (access point
1f@5300)" means that the speaker kept dropping off the network. A check is one sample, one a minute
by default; it fails when the speaker does not answer ssh at all or falls silent before the login
(whether it answers on port 8090 does not count). Minutes with a refused connection (no ssh server
running), a refused login or no sample say nothing about the link and are left out, hence 57. The
brackets hold the end of the access point's radio address and its channel in MHz, when known;
`wifi report` shows the signal and the dropouts of whole days. The alert ends after 10 good minutes
in a row (`[watchdog.wifi] link_back_minutes`), or once the last hour is back to no more lost
minutes than `wifi_link`, and is repeated while it stands. To make it less sensitive, raise
`[watchdog.thresholds] wifi_link` (more than 20 lost minutes of the last hour raise it; 1 to 59) in
the configuration file and restart `serve`. One lost check alone never raises it, so with one
sample an hour (`sample_interval_s = 3600`) it never comes. While it stands and the link is still
bad, the same speaker's own `unreachable` alert waits: one fault, one alert. So a speaker that is
off or without power stays a `wifi-link` alert for as long as its checks fail, and no `unreachable`
alert comes: check its power too. The `unreachable` alert stops waiting when the link is good again
and the speaker still does not answer, or when a pass cannot judge the link: too few samples in the
last hour, or a sample database it cannot read (the `wifi-link` alert stays open meanwhile). It
then goes out once its own 18 passes are over and its `cooldown_s` has passed. With
`unreachable_scope = "site"` a speaker that waits does not count towards the site's one alert.
Muting `wifi-link` in a notifier's `muted_kinds` that still gets `unreachable` ends the waiting for
every notifier, so `unreachable` alerts then come as usual.

**A deliberate change: `accept`.** After a button removed on purpose, a speaker moved to
another account, or a speaker retired, the alert ends with "If a change above was deliberate, run
`soundtouch-watchdog accept`". A button given another station needs no `accept`: it raises
`disagrees` while the speaker and the service's copy differ, and nothing once both hold the new one.
Run `accept --dry-run` first (the old last-known-good is not kept), then `accept`, as the run user.
It takes EVERY completely read speaker as its new last-known-good, not only the one you changed, so
a button another speaker really lost on both sides is accepted with it and never alerted again:
read each `accepted` line of the dry run and restore what you did not change first. For a speaker
that lost button 6 it reads:

```text
accepted      Kitchen (00005E005301): buttons 1, 2, 3, 4, 5, 6 -> 1, 2, 3, 4, 5
```

A speaker with no change reads `unchanged`. `not accepted` names why a speaker could not be read
completely (`did not answer`, `it is wedged`): it keeps its old last-known-good and its alerts, so
put that right and run `accept` again.

It clears only the alerts that are a difference against the old last-known-good. On a speaker you
keep, none of these five is one, so none is cleared: `account-short`, `disagrees`, `unreachable`,
`wifi-link`, `clock-reset`.

**A retired speaker:** first remove it from AfterTouch's device list (look in AfterTouch's own admin
page, `http://<service-host>:8000/admin`), then `accept`. The dry run
shows it as `retired ... no longer in the service's device list`; `accept` then forgets it with
every alert about it, `unreachable` included. While AfterTouch still lists it, a speaker that is
switched off is `not accepted` and stays `unreachable`.

**A station deleted in the player on purpose** first shows as `account-short` on every speaker of
the account: the service's copy lost the button while the speakers still hold it. That is not
settled by `accept` and is not a setting to edit or mute. Wait until the account sync has removed
the button from the speakers too (`check` no longer lists `account-short`). AfterTouch and the
speakers do that sync, not the watchdog; soundtouch-decloud measured under 30 seconds on six
speakers. The watchdog then
reports a `short` "gone from the speaker and the service since last-known-good", which `accept`
settles.

**A deleted station that comes back** was put back by a live preset repair: the account repair
copies back a button every speaker still holds once the account stood unchanged for `quiet_s`
(180 s), and the short repair stores a button a speaker lost while the service's copy or the other
speakers still hold it. Each has its own `dry_run`, so holding only one lets the other undo the
delete. In this order:

1. Set `[watchdog.repair] dry_run = true`, which holds every repair kind, and restart `serve`.
2. With every speaker of the account switched on, delete the station again and wait until `check`
   lists neither `account-short` nor `short` for it: it is gone from the speakers and the copy.
3. Run `accept --dry-run`; when every speaker of the account reads `accepted`, run `accept`.
4. Set `dry_run = false` again and restart `serve`.

If neither preset repair was live, the watchdog did not put it back.

## Repairs: opt-in, and each starts as a dry run

All are off by default (`[watchdog.repair] enabled = false`, `dry_run = true`); `kinds` picks
which (default `["account-short"]`). A dry run reports what it would do and writes nothing. It acts
only on a fault, so on a healthy site it reports nothing, and that is the result to wait for before
switching a kind live. `self-check` names each kind as live or dry run from the files as they are,
and adds `paused by a changed setting: <kind>` for one that a change made
without a file pauses, by a command or over the status socket;
the running `serve` names what it loaded in the line it logs at its start, such as
`serve started; repair: account-short dry run, wedged live`. A start message names them too, but a
restart alone sends none by default. By default a dry run and a repair that failed send a report,
and a repair that worked sends none (`repairs = "always"` in a notifier's messages table sends every
one).

One kind alone, here the wedge repair as a dry run:

```toml
[watchdog.intervals]
pass_deadline_s = 346

[watchdog.repair]
enabled = true
kinds = ["wedged"]
# live: dry_run = false here AND in [watchdog.repair.wedged]
```

With the clock repair beside it, still a dry run, the budget and the deadline must be raised too:

```toml
[watchdog.intervals]
pass_deadline_s = 356

[watchdog.repair]
enabled = true
kinds = ["wedged", "clock-reset"]
repair_budget_s = 160
```

| Kind            | What a repair does                                                                 | Live needs, beside `enabled = true` and the kind in `kinds`                    |
|-----------------|------------------------------------------------------------------------------------|--------------------------------------------------------------------------------|
| `account-short` | copies the speakers' own preset back into the account's copy, one account per pass | `dry_run = false`, `[watchdog.repair.account] dry_run = false`                 |
| `short`         | stores a lost button back on the speaker (listed only beside `account-short`)      | `dry_run = false`, `[watchdog.repair.short] dry_run = false`                   |
| `wedged`        | presses POWER once on a speaker stuck in setup for 3 minutes, one speaker per pass | `dry_run = false`, `[watchdog.repair.wedged] dry_run = false`                  |
| `clock-reset`   | sets the clock over ssh through the speaker's own ntpd (route A only)              | `dry_run = false` (its own `[watchdog.repair.clock] dry_run` is false already) |

- With `wedged` enabled, `serve` looks at every speaker once a minute between its passes
  (`[watchdog.repair.wedged] look_every_s`, 60) and presses one that was stuck for `press_after_s`
  (180) without a break, before its alert is confirmed. A speaker that comes back stuck from a power
  cut is pressed about four minutes later. POWER also ends a setup somebody started on purpose, to
  pair a speaker or join it to a Wi-Fi: before that, in `[watchdog.repair.wedged]`, raise
  `press_after_s` above the time needed (at most 3600) or set `dry_run = true`. Restart `serve` after
  the change, and again after you put it back.
- `disagrees` is never repaired: which station is right is the owner's choice.
- Enabling repair at all, a dry run included, is refused (exit 78) until
  `[watchdog.intervals] pass_deadline_s` (default 300) is longer than one slow pass plus
  `[watchdog.repair] repair_budget_s` (default 150): at least 346 at the defaults,
  however many speakers there are (the deadline grows by itself on a larger site).
- Some choices need more than the default budget. At the default timeouts these two keys,
  in the same tables, must be at least:

  | Repair                                   | `repair_budget_s` | `pass_deadline_s` |
  |------------------------------------------|-------------------|-------------------|
  | `account-short` live                     | 245               | 441               |
  | `account-short` live, `short` listed too | 253               | 449               |
  | `wedged` beside `clock-reset` live       | 225               | 421               |

  Other combinations need more again. The refusal names the figures for yours, and CONFIG.md, the
  "Repair" sections, explains them.
- With `account-short` listed, repair also needs `[watchdog.repair] speaker_service_url` (the
  service as the SPEAKERS reach it, never loopback) and `alerts.confirm_hold_s` above 0. Each
  preset or POWER kind needs one notifier that carries both its alert and the repair reports: in
  its `[watchdog.messages.<email or ntfy>]` table, neither `alerts` nor `repairs` is `"never"`, and
  the kind is not in `muted_kinds`. The defaults do.
- `repair --speaker <device id or address> --dry-run` judges one speaker's account now, as a pass
  would; without `--dry-run` it repairs. A fault no `serve` pass has confirmed yet is refused
  `not-confirmed`: run it after a pass.
- A preset repair that did not hold, spread to another speaker, or was interrupted latches
  automatic account repair off; every message and `self-check` say so. Read the repair's report,
  then run `repair-reset` to turn it back on.
- **"repair held" in `self-check`:** a POWER press did not clear that speaker, and since POWER is
  a toggle the watchdog never presses it again. Restart the speaker by pulling its power plug and
  plugging it back in, then `release-speaker <device id>` (the id `self-check` lists), as the run
  user, so the wedge repair may press it again. `repair-reset` does not release it.

## Exit codes

| Code | Meaning                                                                                                                                                                                                                                                                      |
|------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| 0    | done, or nothing wrong: no findings (`check`), nothing to repair (`repair`), every notifier took it (`test-alert`)                                                                                                                                                           |
| 1    | it ran and the answer is no: findings (`check`), problems listed (`self-check`, `install-service`), a delivery failed (`test-alert`), not repaired (`repair`), latched again (`repair-reset`), not held (`release-speaker`), no sample in the days asked for (`wifi report`) |
| 2    | could not tell: no speaker list, a corrupt or locked state file, no sample database yet (`wifi report`), or the command itself failed; also a mistyped or refused option, such as `wifi report --days` above 365                                                             |
| 70   | a pass ran past its deadline; the service manager restarts `serve`                                                                                                                                                                                                           |
| 75   | try again later: the name in `repair.speaker_service_url` did not resolve now, or `serve` sent a start message no notifier took                                                                                                                                              |
| 78   | configuration, or run as the wrong user: no notifier, an unknown key, a state or lock file another user owns (a `serve` once run as root), a preset repair that a changed setting pauses (`repair`). Read the line it prints                                                 |

## Common mistakes

| Mistake                                                                | Instead                                                               |
|------------------------------------------------------------------------|-----------------------------------------------------------------------|
| `sudo soundtouch-watchdog accept` or `self-check`                      | run it as the user `serve` runs as; only `install-service` takes root |
| a Windows install with Task Scheduler or a Windows service             | Linux only: route A on a Linux host, or B on a Linux Docker host      |
| a public ntfy topic such as `soundtouch`                               | a long random topic, a reserved one, or your own ntfy server          |
| waiting for a real fault to see whether alerts arrive                  | `test-alert` (with `--heartbeat` when a heartbeat URL is set)         |
| starting `serve` on a site with empty buttons                          | refill first, `check` until it exits 0, then start                    |
| muting or "configuring away" `account-short` after a deliberate delete | let the delete reach the speakers, then `accept`                      |
| switching a repair straight to live                                    | run it as a dry run first and read its reports                        |
| pressing POWER again on a speaker listed under "repair held"           | restart it by its plug, then `release-speaker <device id>`            |

## When to use soundtouch-decloud instead

Moving speakers off the Bose cloud, finding or verifying a station's stream URL, writing presets,
rooting a speaker or enabling its ssh, and a `fell-off` speaker that points at Bose again all
belong to the `soundtouch-decloud` skill. This skill starts once the speakers play from
AfterTouch.
