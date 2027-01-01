# What the watchdog checks and how it alerts

## A pass

`soundtouch-watchdog serve` runs as a service next to AfterTouch. Every 10 minutes it:

1. asks the AfterTouch service for its list of speakers, its version and the radio registry it
   hands out;
2. reads every speaker on that list: its presets, its sources, what it is playing, its clock, and
   the copy of its presets the service keeps for the speaker's account;
3. compares what it read with the service's copy and with the *last-known-good*, the last state in
   which everything agreed, kept in a small state file;
4. raises a finding for each fault, and alerts only once a finding has lasted long enough to be
   real.

Once a day it also fetches the start of every preset's stream, from the host it runs on, to catch
stations that moved or died.

## What it checks

There are 18 kinds of finding. Two of them are reported but never alert.

| Finding                   | What it means                                                                                      | Alerts | What you do                                                                 |
|---------------------------|----------------------------------------------------------------------------------------------------|--------|-----------------------------------------------------------------------------|
| `short`                   | a speaker answered, but a preset button is empty                                                   | yes    | restore the preset, or "Keep ours" in the AfterTouch player                 |
| `account-short`           | the speaker still has its presets, but the service's copy for its account is thin or empty         | yes    | restore the service's copy before the next account sync empties the speaker |
| `disagrees`               | the service's copy and the speaker hold different stations on a button                             | yes    | settle each button in the player: "Keep ours" or "Take the speaker's"       |
| `wedged`                  | the speaker answers but will not play (stuck in setup)                                             | yes    | press POWER on the speaker once, or switch on the wedge repair              |
| `unreachable`             | the speaker did not answer, or its radio source is not ready (alerts after 18 passes, three hours) | yes    | check its power and network                                                 |
| `wifi-link`               | more than 20 minutes of the last hour were lost on the speaker's Wi-Fi (needs Wi-Fi sampling)      | yes    | check its power, its access point and the distance, or use the cable        |
| `fell-off`                | a speaker points at Bose again, its account is lost or changed, or the service no longer lists it  | yes    | re-run the soundtouch-decloud migration step the alert names                |
| `clock-reset`             | the speaker's clock is far off (it resets to 2015 after a power cut; HTTPS stations then fail)     | yes    | switch on the clock repair, or set it with soundtouch-decloud's clock step  |
| `station-dead`            | a preset's stream is gone, returns a web page, or is not audio (checked daily)                     | yes    | find the station's current stream (soundtouch-decloud `validate`)           |
| `service-down`            | the AfterTouch service did not answer                                                              | yes    | look at the AfterTouch container                                            |
| `no-speakers`             | the service is up but lists no speaker, and no last-known-good names one                           | yes    | check that `service_url` names the right AfterTouch instance                |
| `registry-foreign`        | the radio registry the service hands out names a host no speaker uses                              | yes    | set AfterTouch's `server_url`, then restart the speakers                    |
| `registry-entry-missing`  | the radio registry lacks the internet radio or TuneIn entry a speaker needs                        | yes    | look at the AfterTouch container and its release, then restart the speakers |
| `registry-unreadable`     | the service answers, but its radio registry cannot be read (alerts after 3 passes)                 | yes    | look at the AfterTouch container and its log                                |
| `device-entry-unreadable` | an entry in the service's device list is not a usable IP address                                   | yes    | fix that entry in AfterTouch's device list                                  |
| `notifier-failing`        | the watchdog itself could not deliver its alerts (mail server, ntfy)                               | yes    | check that notifier's settings and server                                   |
| `unregistered`            | a speaker reports no account (firmware 20 adapters do this)                                        | never  | nothing: it is expected                                                     |
| `absolute-location`       | a radio preset is stored in an older address form; it still plays                                  | never  | optional: AfterTouch's Health tab rewrites it                               |

## How it alerts

- It sends email, ntfy push messages, or both; every message goes through each notifier
  configured.
- A blip does not raise an alarm: a finding has to be seen on several passes in a row before it
  alerts. Most need one to three; `unreachable` needs 18 (three hours), because a speaker that
  sleeps on WiFi looks exactly like a dead one for a while. All thresholds are settings.
- Unreachable speakers alert one by one, or, with `[watchdog.alerts] unreachable_scope = "site"`,
  as one alert for the whole site that names every speaker away at the time. See
  [CONFIG.md, "Unreachable speakers"](../CONFIG.md#unreachable-speakers-one-alert-per-speaker-or-one-for-the-site).
- When an alert falls due, the watchdog waits five minutes and reads again; if the fault is gone,
  no alert goes out.
- An open fault is repeated at most every six hours, and you get a recovery message when it clears.
- Each message has three levels per notifier: always, only when something is wrong (the default), or
  never. See [CONFIG.md, "Messages"](../CONFIG.md#messages-which-notifier-is-sent-what).
- Every message can be sent in English, German, Spanish, French, Italian or Russian: one setting,
  `[watchdog.messages] language`. The log and the command line are English.
- With Wi-Fi sampling on (off by default), a daily report shows each speaker's signal, dropouts,
  channels and access points over the last week, as charts in the mail. By default the mail comes
  only when something was wrong; `wifi_report = "always"` sends it every day. A speaker that lost
  more than 20 minutes of the last hour is alerted as `wifi-link`, long before `unreachable` would
  be. See [CONFIG.md, "Wi-Fi sampling"](../CONFIG.md#wi-fi-sampling).
- It watches itself: a start message when it was down for more than an hour (saying how long), an
  optional heartbeat ping to a dead-man service such as healthchecks.io, and the `notifier-failing`
  finding when its own alerts cannot be delivered.

## The repairs

Out of the box the watchdog is strictly read-only: it never writes to a speaker or to the service.
Every alert says what is wrong and what fixes it, and you make the fix.

Four repairs are opt-in. Each starts as a dry run that only says what it would do. By default you
are told of a repair that failed and of what a dry run would do, and not of a repair that worked.

### Presets lost from the service

A button that the service's copy of an account lost, while every speaker of the account still holds
it, is copied back from the speaker. At most one account is repaired per pass, and a later pass
checks that it held. A repair that did not hold switches the preset repair off until you run
`repair-reset`. Settings: [CONFIG.md, "Repair: the account (presets)"](../CONFIG.md#repair-the-account-presets).

### Presets lost from a speaker

This one is switched on beside the preset repair. A button a speaker lost is stored back on the
speaker itself, from the service's copy or, when that lost it too, from the account's other
speakers. Settings:
[CONFIG.md, "Repair: a speaker short of a button (store)"](../CONFIG.md#repair-a-speaker-short-of-a-button-store).

### The clock

A speaker whose clock a power cut reset is set right over ssh, by the speaker's own ntpd, and
checked with a fresh read. Each speaker is tried at most once in six hours by default. One that ssh
cannot reach at all is tried again on every pass, but reported to you at most once in six hours.
Every attempt is logged. Settings:
[CONFIG.md, "Repair: the speaker clock"](../CONFIG.md#repair-the-speaker-clock).

### A stuck speaker

A speaker that answers but is stuck in setup is pressed POWER once. While this repair is on, the
watchdog looks at every speaker once a minute and presses one that was stuck for 3 minutes without a
break, after two more reads 5 s apart both find it stuck. Several stuck speakers are pressed one
after the other.

- If you put a speaker into setup yourself, to pair it, you have these 3 minutes. Raise
  `press_after_s` first if you need longer.
- A speaker that wakes into playback switches the preset and POWER-press repairs off until you run
  `repair-reset`. The clock repair keeps running.
- A speaker the press did not clear is not pressed again until you restart it and run
  `release-speaker <device id>`.

Settings: [CONFIG.md, "Repair: a wedged speaker (POWER)"](../CONFIG.md#repair-a-wedged-speaker-power).
