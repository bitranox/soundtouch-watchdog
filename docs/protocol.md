# The status socket

`soundtouch-watchdog serve` answers other programs on its host over a Unix socket: how the site
stands, how each speaker's Wi-Fi is now, and how it was over the last day, week or month. They can
also read the watchdog's settings and change some of them: which messages it sends, when, and in which
language. A page that shows the speakers is written against this contract, version 1.

No request reaches a speaker, and no answer holds a password, a mail address or an ntfy topic. A URL
inside a name or a text ends at its host. Nobody logs in here: whoever may open the socket may change
those settings, unless `[watchdog.api] change_settings = false` keeps them as they are.

## Reaching it

The socket is `api.sock` in the directory systemd makes for the service, so
`/run/soundtouch-watchdog/api.sock` for a unit of the default name. A `serve` that systemd does not
start has no such directory, and no socket until `[watchdog.api] socket_path` names one; the setting
moves the service's socket too. `soundtouch-watchdog self-check` prints where the socket is configured
to be, not whether it is open. Root and the service's own user may open it; `[watchdog.api] group`
names a group that may as well. A path of your own must be in a directory the service may write and
the caller can see, which `/tmp` is not: see
[CONFIG.md](../CONFIG.md#the-status-socket-what-other-programs-may-ask).

| What a caller sees                            | What it means                                           |
|-----------------------------------------------|---------------------------------------------------------|
| no socket file, or the connection refused     | the watchdog is not running, or its socket is off       |
| permission denied                             | this user may not ask                                   |
| `EAGAIN` while connecting                     | too many callers wait: ask again later, as after `busy` |
| connected, and no answer in the caller's time | the watchdog is not answering                           |
| `not_ready`                                   | it runs and has not completed its first pass            |

## One question, one answer

A caller connects, sends one JSON object on one line, reads one JSON object on one line, and the
watchdog closes the connection. The next question is a new connection.

- A request is at most 4 KiB, its line end included. An answer is at most 256 KiB.
- A caller has `request_timeout_s` (5 s) to send its line and as long again to take the answer.
- At most `max_connections` (8) callers are answered at a time; one more is told `busy` and closed
  without its question being read. Its own send can then fail: read the answer all the same.
- Read the answer up to its line end, not up to the end of the connection: behind a refusal the
  connection can end with a reset, and a read that fails there loses the line before it.
- A caller that sends nothing is closed without an answer.

`status` and `wifi_now` are cheap enough to ask every 10 seconds. A history reads the stored samples
of its whole range: ask for it once a minute, and one at a time. Wait at least 10 seconds for an
answer: 30 days can take some seconds to read on a small host, and a locked database is waited for
5 seconds before the answer is `busy`. A caller that leaves earlier does not stop the reading, so
its next question for a history can be told `busy`.

### The request

| Field       | Value                                                                                                                     |
|-------------|---------------------------------------------------------------------------------------------------------------------------|
| `version`   | `1`                                                                                                                       |
| `command`   | `status`, `wifi_now`, `wifi_history`, `settings`, `set_setting` or `reset_setting`                                        |
| `device_id` | `wifi_history` only: the speaker's id, 12 hex digits in either case                                                       |
| `range`     | `wifi_history` only: `24h`, `7d` or `30d`, up to now                                                                      |
| `id`        | `set_setting` and `reset_setting`: the setting's `id`, as `settings` tells it                                             |
| `value`     | `set_setting` only: the new value, a text or a list of texts, as the setting's `type` asks                                |
| `expected`  | `set_setting` and `reset_setting`, the value the caller last saw; leave it out, never `null`, to change whatever is there |

### The answer

| Field         | Value                                             |
|---------------|---------------------------------------------------|
| `version`     | the version of the answer                         |
| `ok`          | `true` with `data`, `false` with `error`          |
| `command`     | what was asked; only while `ok`                   |
| `answered_at` | the watchdog's clock when it answered             |
| `data`        | the answer, as described for each command below   |
| `error`       | `code`, `message`, `field`, `versions`, `failing` |

In an `error`, `code` is one of the words below, `message` says it for a person, `field` names the
request's field that is wrong or is `null`, `versions` lists the versions this watchdog speaks, and
`failing` is as in `status`, set only for `not_ready`.

#### Error codes

| Word                  | Meaning                                                                                                                                                                                                                |
|-----------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `unknown_command`     | `command` is missing or not one of those above                                                                                                                                                                         |
| `bad_value`           | `field` is missing or not allowed, or the `device_id` is of no speaker that is measured or has samples; without a `field` the line is no JSON object, or it holds a field no command takes whose name is no plain word |
| `too_large`           | the request, or the answer it asks for, is over its limit                                                                                                                                                              |
| `busy`                | too many callers, another history being read, or a locked database: ask again later                                                                                                                                    |
| `not_ready`           | no pass has completed since the watchdog started                                                                                                                                                                       |
| `sampling_off`        | `wifi_history` while Wi-Fi sampling is switched off in the settings, for any speaker                                                                                                                                   |
| `unsupported_version` | the request's `version` is not one of `versions`                                                                                                                                                                       |
| `not_changeable`      | with the `field` `id`: only the configuration files set this one; without a `field`: nothing can be changed, and `why_fixed` of `settings` says why                                                                    |
| `changed`             | the setting's value is no longer the one `expected` names: read `settings` again                                                                                                                                       |
| `not_stored`          | the change could not be stored, for example on a full disk; the old value holds, and the watchdog's log says why                                                                                                       |
| `internal_error`      | the watchdog could not read its own data; its log says why                                                                                                                                                             |

## Reading an answer

- **Ignore a field of an answer you do not know, and show a word you do not know as unknown.** New fields and new
  words come without a new version. A word is never used again with another meaning.
- **Decide on the words, never on the texts.** `name`, `detail`, `error`, `fix` and `message` are
  for a person and may change. A name or a text can hold any character: escape it.
- What a speaker or the service sent is cut, with `...` at the end: a `detail` and an `error` to
  at most 300 characters, every other text of theirs to at most 100 characters. A speaker shows at
  most 12 of its buttons, and at most 50 faults are told, so no speaker fills an answer alone. The
  settings do not limit the number of speakers: 80 with six buttons each fit an answer beside 50
  faults, every text that long in plain letters, and over 200 with ordinary names. A site with more
  to show than an answer holds is told `too_large`.
- **`null` means nobody knows.** It never stands as `0` or an empty text.
- Times are whole epoch seconds (UTC) in fields that end in `_at`; lengths of time are seconds in
  fields that end in `_s`. Signals are dBm, so nearer to 0 is better.
- A speaker is the same one while its `device_id` is the same; its name and its address change. An
  id is spelled as the speaker or the service gives it, so compare ids without regard to upper and
  lower case. In `status` it is the speaker's address while nobody knows the id.

## `status`

The site as the last completed pass left it. The answer does not start a pass.

| Field                  | Value                                                                                                                                                                                                 |
|------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `watchdog_version`     | the program's version                                                                                                                                                                                 |
| `site`                 | the site's name from the settings                                                                                                                                                                     |
| `last_pass`            | `kind` (see [Passes](#passes)), `started_at`, `completed_at`                                                                                                                                          |
| `site_pass_s`          | seconds from the start of one regular pass to the next: a `completed_at` older than twice that is late                                                                                                |
| `failing`              | `count` passes failed in a row since `since_at`; `null` while none has                                                                                                                                |
| `findings`             | the faults that stand, at most 50                                                                                                                                                                     |
| `finding_count`        | all of them                                                                                                                                                                                           |
| `speakers`             | one entry for each `device_id`, by name                                                                                                                                                               |
| `service`              | the AfterTouch service                                                                                                                                                                                |
| `messages`             | whether the owner is told of anything                                                                                                                                                                 |
| `repairs_stopped`      | why the repairs of buttons and by the power key are stopped (`reason`), and `since_at`; `null` while they are not                                                                                     |
| `repairs_paused`       | the kinds of fault the watchdog is set to repair and does not, since a changed setting leaves no notifier that is sent both the alert and the reports of repairs; `short` pauses with `account_short` |
| `state_replaced_at`    | a damaged state file was found and replaced then, and no message told it yet                                                                                                                          |
| `samples_replaced_at`  | the same for the Wi-Fi samples                                                                                                                                                                        |
| `settings_replaced_at` | the same for the settings changed at run time; the configuration holds for every setting not changed since                                                                                            |

When more than 50 faults stand, the site and each speaker take turns: the first fault of each kind
that is the site's own, then the first of each speaker, then the second of each, and so on. In
each of these a fault that alerts comes before one that never does. A dead station counts for the
speaker that holds it.

Each of `findings`:

| Field      | Value                                                                                                                                           |
|------------|-------------------------------------------------------------------------------------------------------------------------------------------------|
| `kind`     | what is wrong, see [Faults](#faults)                                                                                                            |
| `subject`  | who it is wrong with: a speaker's `device_id`, or a text that names the site, the service, an entry of its device list, a station or a notifier |
| `name`     | the same for a person                                                                                                                           |
| `detail`   | what was measured, up to its first URL; `null` for `notifier_failing`                                                                           |
| `since_at` | when it was first seen                                                                                                                          |
| `standing` | what became of its alert, see [Alerts](#alerts)                                                                                                 |
| `fix`      | what the owner can do                                                                                                                           |

No field of a fault is a key, nor are several together: two dead stations of one host have the same
`kind` and `subject`, and can have the same `name`.

A `detail` ends at its first URL. What follows a URL, often the reason, is in the `error` of the speaker
or of the `service`.

Each of `speakers`:

| Field            | Value                                                                                                                                     |
|------------------|-------------------------------------------------------------------------------------------------------------------------------------------|
| `device_id`      | its id; its address while nobody knows the id                                                                                             |
| `name`, `ip`     | its name and its address                                                                                                                  |
| `known_by`       | who names it, see [Speakers](#speakers)                                                                                                   |
| `reachable`      | it answered                                                                                                                               |
| `error`          | why it did not; `null` when it did                                                                                                        |
| `read_at`        | when it was read                                                                                                                          |
| `radio_ready`    | it can play internet radio; `null` when it did not answer                                                                                 |
| `wedged`         | it answers and cannot play; `null` when it did not answer                                                                                 |
| `source`         | the speaker's own word for what it plays from, such as `STANDBY`; `null` for none                                                         |
| `presets`        | its buttons: `slot` 1 to 6, `name`, and the speaker's own word for the `source`; empty when it holds none, `null` while nobody knows them |
| `presets_read`   | `false`: the buttons are those of its last reading that found it ready to play                                                            |
| `clock_offset_s` | its clock less the watchdog's                                                                                                             |
| `last_good_at`   | when it was last seen healthy                                                                                                             |
| `repairs`        | the repairs still on record, newest first: `kind` of fault, `started_at` and `result`, see [Repairs](#repairs)                            |

A speaker the service lists at two addresses is told at the one it answers at. It is `reachable` then,
while the fault `unreachable` for the other address stands. A silent speaker the service lists by its
address only can be there twice: once by that address and once by its id.

On record are the speaker's last clock repair, its last press of the power key, and the last repair
of buttons in its account when that was on this speaker. A later repair of buttons on another
speaker of the account takes its place, so a missing entry does not say that nothing was repaired.

`service`: `status` is `up` or `down`, `version` the one it last named, `error` why it did not
answer, `changed` its latest version change (`old`, `new`, `changed_at`), and `unreadable_entries`
the number of entries in its device list that name no address, `null` while it is `down`.

`messages`: `silent` when no notifier is sent anything, `not_sent` the kinds of fault that would alert
and that no notifier is sent, and `failing` the notifiers (`name`) whose last deliveries failed,
`failures` in a row. Three more say what nobody is told, each `true` or `false`: `alerts_off` (no
alert of any kind), `failing_passes_off` (not that the watchdog's own passes fail) and
`damaged_data_off` (not that stored data was damaged). Without any notifier `silent` and these three
are `true` and `not_sent` is empty.

## `wifi_now`

| Field        | Value                                                                                  |
|--------------|----------------------------------------------------------------------------------------|
| `sampling`   | `false` while Wi-Fi sampling is off; the rest is then `null` and empty                 |
| `interval_s` | seconds between two samples                                                            |
| `limits_dbm` | the weakest signal that is still `good`, `fair` and `weak`; below that it is very weak |
| `speakers`   | every speaker that is measured, by `device_id`                                         |

Each of `speakers`:

| Field          | Value                                                                                                      |
|----------------|------------------------------------------------------------------------------------------------------------|
| `device_id`    | its id                                                                                                     |
| `name`         | its name at that sample                                                                                    |
| `sampled_at`   | its last sample; `null` without one in the last 12 hours                                                   |
| `state`        | what that sample says, see [Wi-Fi states](#wi-fi-states); `no_samples` when it is too old to speak for now |
| `signal_dbm`   | the signal                                                                                                 |
| `level`        | how good that is, see [Signal levels](#signal-levels)                                                      |
| `access_point` | `bssid`, `name`, `frequency_mhz`, `channel` and `band`                                                     |

An access point's `name` comes from the settings or the name service. It is looked up in the
background, so it can be `null` in one answer and there in the next.

## `wifi_history`

The range up to now in at most 300 buckets of equal width, oldest first, with one for every stretch
of time, also where nothing was measured.

| Field                               | Value                                                                                                   |
|-------------------------------------|---------------------------------------------------------------------------------------------------------|
| `device_id`                         | the speaker, its id spelled as in `wifi_now`                                                            |
| `range`                             | what was asked                                                                                          |
| `start_at`, `end_at`                | the time covered; the last bucket may reach past `end_at`                                               |
| `bucket_s`                          | seconds of one bucket                                                                                   |
| `first_sample_at`, `last_sample_at` | the first and last sample in it                                                                         |
| `oldest_kept_at`                    | the oldest sample kept of this speaker, `null` without one: nothing is known of it before               |
| `limits_dbm`                        | as in `wifi_now`                                                                                        |
| `buckets`                           | the graph                                                                                               |
| `stretches`                         | the newest 100 times that were not fine, oldest first: `state`, `start_at`, `end_at`                    |
| `stretch_count`                     | all of them                                                                                             |
| `changes`                           | the newest 100 moves to another access point or channel, oldest first: `changed_at`, `before`, `after`  |
| `change_count`                      | all of them                                                                                             |
| `first_access_point`                | the one in use when the range began; the first one seen in it when none was seen in the 12 hours before |
| `access_point`                      | the one named last                                                                                      |

Each of `buckets`:

| Field                                        | Value                                                                                       |
|----------------------------------------------|---------------------------------------------------------------------------------------------|
| `start_at`                                   | where it begins                                                                             |
| `samples`                                    | samples in it, failed ones included                                                         |
| `weakest_dbm`, `median_dbm`, `strongest_dbm` | the signal; `null` when no sample told one                                                  |
| `level`                                      | how good the median is, as the daily mail colours it                                        |
| `seconds`                                    | seconds spent in each [Wi-Fi state](#wi-fi-states); a state that did not occur is not there |

## `settings`

The settings of this watchdog, those a caller may change and those it can only show.

| Field        | Value                                                                                                   |
|--------------|---------------------------------------------------------------------------------------------------------|
| `changeable` | `set_setting` and `reset_setting` are answered here                                                     |
| `why_fixed`  | why they are not, see [Why a setting is fixed](#why-a-setting-is-fixed); `null` while they are          |
| `problem`    | why no stored change holds, see [Trouble with stored changes](#trouble-with-stored-changes); or `null`  |
| `holds_from` | when a change holds: always `next_pass`, the start of the next pass of any kind                         |
| `time_zone`  | the zone a time of day is meant in, such as `Europe/Vienna`; `null` for that of the watchdog's own host |
| `notifiers`  | the notifiers that are set up, `email` and `ntfy` or fewer; see below                                   |
| `settings`   | one entry for each setting                                                                              |

`settings` holds the `messages.email` and `messages.ntfy` settings also of a notifier that is not in
`notifiers`. Leave those out if you like: a change of one is taken and stored, and has an effect once the
notifier is set up in the files.

Each of `settings`:

| Field        | Value                                                                                                             |
|--------------|-------------------------------------------------------------------------------------------------------------------|
| `id`         | its key in the configuration below `[watchdog]`, such as `messages.email.start`; it never changes                 |
| `type`       | what its value is, see [Types of settings](#types-of-settings)                                                    |
| `allowed`    | every word it accepts, for a `level`, a `language` and `finding_kinds` that may be changed; `null` for the others |
| `value`      | what it is set to now; a change holds from the next pass                                                          |
| `configured` | what the configuration files say, and what a reset gives back                                                     |
| `default`    | what the watchdog takes when the files say nothing                                                                |
| `source`     | where `value` comes from: `changed` for a change made at run time, `configuration` for the files                  |
| `changeable` | this one can be changed now                                                                                       |
| `why_fixed`  | why not; `null` when it can                                                                                       |

A change wins over the configuration, the environment included, until it is reset, across restarts and updates too. The
files themselves stay as they are.

A change that is stored can still pause a repair, a level as well as a muted kind: the watchdog repairs
`account_short` and `wedged` by itself only while one notifier is sent both the alert for it and the
reports of repairs. `short` is repaired as part of `account_short`, so it pauses with it. The repair of
`clock_reset` needs no message and goes on.

## `set_setting` and `reset_setting`

`set_setting` changes one setting, `reset_setting` forgets its change, so the configuration files
decide it again. Both answer with what holds then:

| Field        | Value                                          |
|--------------|------------------------------------------------|
| `holds_from` | as in `settings`                               |
| `setting`    | the setting as it stands now, as in `settings` |

- Send a `level`, a `language` and a `time_of_day` as a text, and `finding_kinds` as a list of the words its
  `allowed` holds; an empty list mutes none. `unregistered` and `absolute_location` never alert, so they
  are not among them and are refused.
- Send the `value` you showed as `expected`, and a change somebody else made meanwhile is not
  overwritten: the answer is `changed`. Without it the change is made whatever the value was.
- A change with a field its command does not take is refused as `bad_value`, so a misspelt `expected`
  never changes a setting unasked. `field` names the field sent, such as `expectd`; it is `null` when that
  name is not made of 1 to 40 of the letters `A` to `Z`, `a` to `z` and `_`, as with `x-y`. The other
  commands ignore such a field.
- The `id` is judged before what `value` and `expected` hold: a setting only the files set is told as
  `not_changeable`, and an `id` that does not exist as `bad_value` with the `field` `id`, whatever type
  those two are of.
- The same request twice is no error, so a caller that got no answer can ask again.
- Setting a value the configuration has too is a change as well: it holds even when the files are
  edited later, until it is reset.

## The words

### Passes

| Word      | Meaning                                               |
|-----------|-------------------------------------------------------|
| `site`    | the service and every speaker                         |
| `station` | the same, and every station's stream                  |
| `recheck` | a second look at faults that are about to be reported |

### Faults

| Word                      | Meaning                                                                                                 |
|---------------------------|---------------------------------------------------------------------------------------------------------|
| `short`                   | the speaker lost a button                                                                               |
| `account_short`           | the service's copy of the buttons is thin or empty                                                      |
| `disagrees`               | the service's copy and the speaker hold different stations                                              |
| `unregistered`            | the speaker reports no account; expected on some models                                                 |
| `wedged`                  | the speaker answers and will not play                                                                   |
| `unreachable`             | the speaker does not answer, or its radio source is not ready                                           |
| `wifi_link`               | too much of the speaker's last hour was lost on its Wi-Fi; only with Wi-Fi sampling                     |
| `fell_off`                | the speaker points at Bose again, its account is lost or another one, or the service no longer lists it |
| `clock_reset`             | the speaker's clock is far off                                                                          |
| `station_dead`            | a station's stream is gone or is not audio                                                              |
| `service_down`            | the AfterTouch service does not answer                                                                  |
| `device_entry_unreadable` | an entry of the service's device list is no address                                                     |
| `notifier_failing`        | the watchdog cannot deliver its messages                                                                |
| `registry_foreign`        | the service's radio registry names a host no speaker uses                                               |
| `registry_entry_missing`  | the registry lacks an entry the speakers need                                                           |
| `registry_unreadable`     | the registry cannot be read                                                                             |
| `absolute_location`       | a button is stored in an older form; it still plays                                                     |
| `no_speakers`             | there is nothing to watch                                                                               |

`unreachable` is one fault for each speaker. With `[watchdog.alerts] unreachable_scope = "site"` it is
one fault for all of them, as soon as one speaker is affected: its `subject` is `site`, and its
`detail` begins with the names of those speakers. A speaker whose `wifi_link` alert puts its
`unreachable` one off is not named there. A fault that was reported or owed before stays; it keeps the
names it had until another speaker stops answering.

### Alerts

| Word          | Meaning                                                                                     |
|---------------|---------------------------------------------------------------------------------------------|
| `reported`    | the owner was told                                                                          |
| `owed`        | the owner is to be told, and no notifier has taken it yet                                   |
| `confirming`  | a second look comes first                                                                   |
| `watched`     | not seen often enough yet, too soon after its last alert, or put off by a `wifi_link` alert |
| `not_sent`    | no notifier is sent this kind: the owner is not told                                        |
| `information` | worth showing; it never alerts                                                              |

### Speakers

| Word            | Meaning                                                             |
|-----------------|---------------------------------------------------------------------|
| `both`          | the service lists it and the watchdog knows it                      |
| `watchdog_only` | the service does not list it; it is read where it last answered     |
| `service_only`  | the service lists it; it does not answer and was never seen healthy |
| `unknown`       | the service's list could not be read, or was empty                  |

### Service

| Word   | Meaning           |
|--------|-------------------|
| `up`   | it answered       |
| `down` | it did not answer |

### Repairs

| Word                 | Meaning                                                    |
|----------------------|------------------------------------------------------------|
| `in_progress`        | it has begun                                               |
| `held`               | a later reading found the fault gone                       |
| `did_not_hold`       | the fault came back or never went                          |
| `spread`             | another speaker of the account changed with it             |
| `not_verified`       | no later reading could judge it                            |
| `interrupted`        | the watchdog stopped in the middle of it                   |
| `refused`            | the service refused the write                              |
| `dry_run`            | only said what it would do                                 |
| `cleared`            | the fault was gone at the second look, so nothing was done |
| `press_failed`       | the key press never reached the speaker                    |
| `pressed`            | the key was pressed; the next pass judges it               |
| `woke`               | the press started the speaker playing                      |
| `no_source_answered` | no time server answered the speaker                        |
| `not_connected`      | the watchdog could not log in to the speaker               |
| `no_time`            | the pass ended before the repair could                     |

### Stopped repairs

| Word               | Meaning                                        |
|--------------------|------------------------------------------------|
| `did_not_hold`     | a repair did not hold                          |
| `spread`           | a repair changed another speaker               |
| `interrupted`      | the watchdog stopped in the middle of a repair |
| `state_replaced`   | the record of earlier repairs was damaged      |
| `woke_after_press` | a key press started a speaker playing          |

Stopped are the repairs of buttons and the press of the power key, until
`soundtouch-watchdog repair-reset`. The clock repair goes on.

### Wi-Fi states

| Word            | Meaning                                                          |
|-----------------|------------------------------------------------------------------|
| `ok`            | the link was fine; the signal can still be unknown               |
| `lost`          | the link was gone                                                |
| `not_reachable` | the link was up and the speaker did not answer                   |
| `not_on_wifi`   | the speaker is on no wireless network                            |
| `no_login`      | the speaker refused the login: nothing is known of the link      |
| `check_failed`  | the check brought no usable answer: nothing is known of the link |
| `no_samples`    | nothing was recorded                                             |

A move to another access point or channel is no state: a history tells it in `changes`.

### Signal levels

| Word        | Meaning                    |
|-------------|----------------------------|
| `good`      | at least `limits_dbm.good` |
| `fair`      | at least `limits_dbm.fair` |
| `weak`      | at least `limits_dbm.weak` |
| `very_weak` | below that                 |

### Types of settings

| Word            | Its `value`                                                                             |
|-----------------|-----------------------------------------------------------------------------------------|
| `level`         | when a message is sent: `always`, `on_error` (only when something was wrong) or `never` |
| `finding_kinds` | a list of words from [Faults](#faults); a changeable one takes those in `allowed`       |
| `time_of_day`   | a text as `HH:MM`, from `00:00` to `23:59`                                              |
| `language`      | what every message is written in: `en`, `de`, `es`, `fr`, `it` or `ru`                  |
| `boolean`       | `true` or `false`                                                                       |
| `integer`       | a whole number, in the unit its `id` ends in                                            |
| `text`          | a text                                                                                  |
| `secret`        | `true` while it is set, `false` while it is not; never the secret                       |

### Why a setting is fixed

| Word            | Meaning                                                               |
|-----------------|-----------------------------------------------------------------------|
| `file_only`     | only the configuration files set it                                   |
| `switched_off`  | the owner lets nobody change settings over this socket                |
| `newer_version` | a newer watchdog stored the changes, in a form this one does not know |

### Trouble with stored changes

| Word      | Meaning                                                                                     |
|-----------|---------------------------------------------------------------------------------------------|
| `damaged` | the file of the changes cannot be read: the configuration holds, a change replaces the file |
| `newer`   | a newer watchdog wrote it: the configuration holds, and nothing can be changed              |

## Trying it

```bash
printf '{"version": 1, "command": "status"}\n' |
    sudo socat -t 5 - UNIX-CONNECT:/run/soundtouch-watchdog/api.sock
```

[`docs/examples/status-socket/`](https://github.com/bitranox/soundtouch-watchdog/tree/main/docs/examples/status-socket)
holds recorded exchanges of a made-up site to test a reader with. Each file is a request line and
the line it was answered with.

| File                        | What it holds                                                     |
|-----------------------------|-------------------------------------------------------------------|
| `status.jsonl`              | a fault, a failed notifier, and repairs stopped and paused        |
| `status-newer.jsonl`        | the same from a later watchdog: fields and a word this page lacks |
| `not-ready.jsonl`           | no pass completed yet, and two have failed                        |
| `wifi-now.jsonl`            | one speaker's link                                                |
| `wifi-now-off.jsonl`        | Wi-Fi sampling is off                                             |
| `sampling-off.jsonl`        | a history asked for while sampling is off                         |
| `wifi-history.jsonl`        | a day with a dropout, a move, and no samples before both          |
| `bad-value.jsonl`           | a range that does not exist                                       |
| `unknown-command.jsonl`     | a command that does not exist                                     |
| `unsupported-version.jsonl` | a version this watchdog does not speak                            |
| `busy.jsonl`                | a locked database                                                 |
| `settings.jsonl`            | every setting of that site, two of them changed                   |
| `set-setting.jsonl`         | a message switched off                                            |
| `reset-setting.jsonl`       | the same back to what the configuration says                      |
| `not-changeable.jsonl`      | a change of a setting only the configuration files set            |
| `changed.jsonl`             | a change of a setting somebody else changed meanwhile             |
| `not-stored.jsonl`          | a change that cannot be stored                                    |
