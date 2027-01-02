# Repairs: what the watchdog can fix by itself

Part of the `soundtouch-watchdog` skill: the three rules and the exit codes are in
[SKILL.md](../SKILL.md), the findings in [alerts.md](alerts.md).

**The ssh login on the speakers.** The clock repair and Wi-Fi sampling log in to each speaker over
ssh. Enabling ssh there is the `soundtouch-decloud` skill's job. `[watchdog.ssh]` holds `user`
(`"root"`) and `binary` (`"ssh"`, or an absolute path). There is no key or password to
set: `root` on a speaker with ssh enabled has no password, so the login needs none, and ssh never
asks for one. The first contact stores the speaker's host key in `known_hosts` in the state directory. When a speaker was
reset or replaced and its login fails over a changed key, remove its line there as the run user:
`ssh-keygen -R <speaker address> -f /var/lib/soundtouch-watchdog/known_hosts`.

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
