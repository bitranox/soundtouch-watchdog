# Mail, ntfy, heartbeat and which messages are sent

Part of the `soundtouch-watchdog` skill: install, the three rules and the exit codes are in
[SKILL.md](../SKILL.md). "Run user" is the user `serve` runs as; on route A that is
`sudo -u soundtouch-watchdog`.

## The mail server: every `[email]` key

| Key                            | Default | What it sets                                                                                                              |
|--------------------------------|---------|---------------------------------------------------------------------------------------------------------------------------|
| `smtp_hosts`                   | `[]`    | the mail servers, `"host:port"` each; the second is tried when the first fails                                            |
| `from_address`                 | none    | the sender; many providers accept only the address of the login                                                           |
| `recipients`                   | `[]`    | who gets the mails, a list. Each gets a mail of their own; a message counts as delivered once one of them has it          |
| `smtp_username`                | none    | the login; leave it and the password out when the server asks for none                                                    |
| `smtp_password`                | none    | the password of that login                                                                                                |
| `use_starttls`                 | `true`  | switch to TLS after connecting (STARTTLS). When the server does not offer it, the mail fails; nothing is sent unprotected |
| `starttls_verify`              | `true`  | check the server's certificate. `false` only for a relay of your own with a self-made certificate                         |
| `timeout`                      | `30.0`  | seconds for one step of the delivery; the whole delivery is bounded by `[watchdog.timeouts] email_budget_s`               |
| `local_hostname`               | none    | the name this host greets with; set it where the lookup of its own name is slow                                           |
| `delivery_deadline`            | none    | seconds for one whole delivery; none or `0` is no limit of its own                                                        |
| `recipient_max_count`          | `1000`  | the most recipients one message may have                                                                                  |
| `raise_on_invalid_recipient`   | `true`  | an address that is not one is an error, not skipped                                                                       |
| `raise_on_missing_attachments` | `true`  | only for `send-email --attachment`; alerts have no attachments                                                            |

Port 465 (TLS from the first byte) is not supported: use the server's STARTTLS port, nearly always
587. An unknown key is refused (exit 78).

**Gmail** wants an App Password (Google account, Security, needs two-step verification), not the
account's own password: `smtp_hosts = ["smtp.gmail.com:587"]`, `smtp_username` and `from_address` the
Gmail address. Other providers with two-step verification have the same under names such as "app
password".

**A mail relay on this host or in the house** that asks for no login and offers no TLS:

```toml
[email]
smtp_hosts = ["localhost:25"]
use_starttls = false
from_address = "watchdog@example.com"
recipients = ["you@example.com", "second@example.com"]
```

**Where the password goes.** Route A: into `config.toml` (`root:soundtouch-watchdog`, mode `0640`), or
into a file of its own with the same owner and mode in `config.d` beside it. The files there are read
after `config.toml`, in the order of their names, and the last one wins. The unit reads no environment
file.

```bash
sudo install -d -m 0755 /etc/xdg/soundtouch-watchdog/config.d
sudo install -m 0640 -o root -g soundtouch-watchdog /dev/null /etc/xdg/soundtouch-watchdog/config.d/90-secrets.toml
sudoedit /etc/xdg/soundtouch-watchdog/config.d/90-secrets.toml     # [email] and smtp_password = "..."
```

Route B: into `soundtouch-watchdog.env` (mode `0600`) as
`SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_PASSWORD=...` (three underscores, then two). A list there is JSON:
`SOUNDTOUCH_WATCHDOG___EMAIL__RECIPIENTS=["you@example.com"]`.
`soundtouch-watchdog config --section email` shows what is in force and from which file; it hides the
password.

## Which messages are sent

One level per message and notifier, in `[watchdog.messages.email]` and `[watchdog.messages.ntfy]`:
`"always"`, `"on_error"` or `"never"`. The default is `"on_error"` for every one, except
`wifi_report` by ntfy, which is `"never"`. At that default a first-pass summary is never sent.

| Key                     | The message                                                | What `"on_error"` sends                                                                                       |
|-------------------------|------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------|
| `start`                 | `serve` started, and how long it was not running           | only after more than an hour (`[watchdog.messages] start_outage_s`, 3600), or with damaged or unreadable data |
| `alerts`                | a fault that lasted its threshold                          | all of them                                                                                                   |
| `recoveries`            | a fault that was told of is over                           | all of them                                                                                                   |
| `repairs`               | what a repair did                                          | failed repairs and dry runs, not a repair that worked                                                         |
| `failing_passes`        | the watchdog itself cannot finish its passes               | all of them                                                                                                   |
| `passes_complete_again` | that is over                                               | all of them                                                                                                   |
| `corrupt_state`         | the stored state was damaged and set aside                 | all of them                                                                                                   |
| `first_pass_summary`    | what is held after the first passes                        | none                                                                                                          |
| `wifi_report`           | the daily Wi-Fi report (`[watchdog.wifi] enabled` on)      | a day with trouble, or one that could not be reported                                                         |
| `muted_kinds`           | a list in the same table, not a level: findings never sent | `muted_kinds = ["unreachable"]` sends neither that alert nor its recovery; default: none muted                |

To get every mail while setting up, set the nine levels to `"always"` in the notifier's table, and take
them out again later. A level is set in the files or, while `serve` runs, with `settings set` (below).

| Limit or time                      | Default      | What it sets                                                                                            |
|------------------------------------|--------------|---------------------------------------------------------------------------------------------------------|
| `[watchdog.alerts] min_interval_s` | `3600`       | the seconds between two messages of one notifier, 0 (off) to 86400                                      |
| `[watchdog.alerts] timezone`       | the host     | the time zone of the times in the messages                                                              |
| `[watchdog.wifi] report_at`        | `07:00`      | when the Wi-Fi report is made, a text `"HH:MM"` in `[watchdog.alerts] timezone`                         |
| `[watchdog.wifi] report_days`      | `7`          | how many days it covers                                                                                 |
| `[watchdog.messages] language`     | `"en"`       | the language of mail and ntfy                                                                           |
| `[watchdog.messages] updates`      | `"on_error"` | a level for the mails of an update script of your own, which has to ask for it; the watchdog sends none |

**See a mail before one is due:** `test-alert --notifier email` sends a test message,
`mail-preview --send` a sample with every kind of content to all
configured recipients, and `mail-preview --out DIR` writes one page
per kind to open in a browser. Pictures are in
[docs/mail-previews.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/mail-previews.md).
There is no command that mails one chosen kind.

## No mail arrives

1. Was one due? On a healthy day none is. As the run user, `settings list` shows each level and what
   was changed without a file, `self-check` whether passes run and a notifier fails.
2. Run `test-alert --notifier email` as the run user. Exit 1 names the reason: a wrong port or a
   firewall (no connection), a refused login (Gmail: App Password), a refused sender
   (`from_address`), a server without STARTTLS, a certificate that does not fit. Exit 78: the
   configuration is refused, and the line says which key.
3. Exit 0 and still nothing in the inbox: the server took it. Look in the spam folder, then at the
   server's log or the provider's bounce mail.
4. The test arrives, alerts do not: `serve` read its configuration when it started. Run
   `sudo systemctl restart soundtouch-watchdog.service` after an edit of the mail settings (which
   edits need `install-service` instead: install.md, "Running it").

## ntfy, the heartbeat, and how the messages behave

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
  soundtouch-watchdog settings set messages.email.muted_kinds unreachable,wifi-link   # the whole list
  soundtouch-watchdog settings set messages.email.muted_kinds ""                      # none muted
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
