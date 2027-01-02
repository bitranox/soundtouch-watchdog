# Alerts: what each finding means and what fixes it

Part of the `soundtouch-watchdog` skill: the three rules and the exit codes are in
[SKILL.md](../SKILL.md), the repairs in [repairs.md](repairs.md).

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
