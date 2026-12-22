---
name: soundtouch-watchdog
description: Use when Bose SoundTouch speakers already run on a self-hosted AfterTouch service and need watching - installing or configuring soundtouch-watchdog (systemd install-service or Docker Compose), email or ntfy alerts and a dead-man heartbeat, reading an alert such as short, account-short, disagrees, wedged, unreachable, fell-off, clock-reset or station-dead, accepting a deliberate preset change, switching on the preset, wedge or clock repair, a speaker listed under "repair held", repair latched off, or a watchdog command that exits 75 or 78.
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
`soundtouch-watchdog config --section watchdog`, which shows every key, its value and where it
came from. Never invent a configuration key: a `[watchdog]` key that does not exist is refused
(exit 78), not ignored. The two manuals this skill names are
[INSTALL.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md) and
[CONFIG.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md); the
example files are in
[docs/examples](https://github.com/bitranox/soundtouch-watchdog/tree/main/docs/examples).

## Three rules that decide the outcome

**Run every command that touches the state as the user `serve` runs as, never as root.**
That is `accept`, `self-check`, `repair`, `repair-reset` and `release-speaker`. As root (a plain
`sudo`) they exit 78 and change nothing, since the state file belongs to the service user. A
`serve` started by hand through `sudo` does the harm: it leaves root-owned files in the state
directory, which the service can no longer use. On the systemd route
`sudo -u soundtouch-watchdog` runs a command as that user, for example
`sudo -u soundtouch-watchdog soundtouch-watchdog self-check`; the state directory there is
`/var/lib/soundtouch-watchdog` (`/var/lib/<unit name without .service>`), and every file in it
belongs to the run user. Only `install-service` runs as root. `test-alert`, `check` and
`mail-preview` touch no state and run as any user who can read the configuration: on route A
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
owner runs it on a Linux host or in a Linux container.

| The host                                            | Route                                                       |
|-----------------------------------------------------|-------------------------------------------------------------|
| Linux with systemd 242 or newer                     | A: `install-service` (the primary route)                    |
| Linux without systemd, a NAS, a Docker host         | B: the Docker Compose example, `docs/examples/compose.yaml` |
| Windows or macOS (for example AfterTouch in Docker) | B, on a Linux Docker engine; or a small Linux box with A    |

Route B needs Docker Compose v2.23.1 or newer. The clock repair is supported on route A only:
the container has no ssh client and no `ip`.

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
4. `sudo soundtouch-watchdog install-service --print` previews the unit and changes nothing.
5. `sudo soundtouch-watchdog install-service` (add `--wait 900` to wait for the first pass).
   "installed, not yet run (first pass pending)" is exit 0, not a failure: run `self-check` as
   the run user a few minutes later.
6. As the run user: `test-alert`, then `self-check` (both must exit 0).

**Running it (route A).** `serve` reads its configuration only when it starts, so after an edit
run `self-check` as the run user, then `sudo systemctl restart soundtouch-watchdog.service`. Run
`install-service` again instead (same options; it restarts the unit) when the edit changes how
long a stop may take: `pass_deadline_s`, a timeout, `max_parallel`, `[watchdog.service_manager]`, or more
speakers or streams (`--speakers`, `--streams`). What `serve` printed, a refusal included, is in
`sudo journalctl -u soundtouch-watchdog.service -n 50`. After exit 78 systemd does not start it
again: fix the cause, then restart it. After any other failure it comes back within about a minute.

A second site on the same host needs its own `--profile` and `--unit-name`.

**Route B (Compose).** Copy `docs/examples/compose.yaml` and
`docs/examples/soundtouch-watchdog.env.example` into a deployment directory outside the checkout
(INSTALL.md uses `/opt/soundtouch-watchdog`). Secrets go in `soundtouch-watchdog.env` (mode
`0600`), settings without secrets in `config/config.toml` (mode `0644`, the container runs as
UID 10001). Create the two external volumes `soundtouch-watchdog-state` and
`soundtouch-watchdog-uv-cache` and `chown` them to `10001:10001`, as INSTALL.md shows. Then
`sudo docker compose config -q`, `sudo docker compose up -d --force-recreate` (`compose.yaml`
sets the restart policy, so the container comes back by itself), and run commands
through `uvx` inside the container:
`sudo docker compose exec soundtouch-watchdog uvx soundtouch-watchdog==<version> self-check`,
where `<version>` is the one `compose.yaml` pins. `service_url` must be an address the container
can reach. After an edit of either file, run the same `up -d --force-recreate`; `serve`'s output is
in `sudo docker compose logs`.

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
  test message through each notifier and says what each did (exit 0 all took it, 1 any failed).
  `--notifier ntfy` tries one; `--heartbeat` also pings the heartbeat URL.
- **Dead-man heartbeat:** `[watchdog.heartbeat] secret_url` is fetched after every completed pass,
  so a service such as healthchecks.io notices when the watchdog stops or cannot alert.
- ntfy and the heartbeat ignore `HTTPS_PROXY`/`HTTP_PROXY`: a host that reaches the internet only
  through a proxy can alert by email only.
- Which notifier gets which message: `[watchdog.messages.email]` and `[watchdog.messages.ntfy]`
  (CONFIG.md, "Messages"). Each notifier gets at most one message an hour
  (`[watchdog.alerts] min_interval_s`); what the floor holds back is sent later, not lost. The
  start message has an hourly floor of its own, so a restart does not delay an alert.

## Make the first run a good one

The watchdog compares each speaker with the service's copy of its presets and with its
*last-known-good*, the last reading in which everything agreed. A last-known-good is taken only
from a complete, clean reading: the speaker answered, its radio source is READY, it is not wedged,
the service's copy was read, and nothing about it reached the owner.

That has two consequences for the first run:

- A speaker that is short against the service's copy alerts on the first pass and gets no
  last-known-good until it is fixed. The first-pass summary lists what is held so far, until every
  speaker has one.
- **A button gone from BOTH the speaker and the service before the first pass is never seen:**
  the two sides agree, and there is no earlier last-known-good to remember it.

So before the first `serve`: refill every preset the way it should be (in the AfterTouch player
or on the speaker), then run `soundtouch-watchdog check` until it exits 0 (`--stations` also
probes every stream). Already started on a broken site? Refill the presets; the next clean pass
of each speaker becomes its last-known-good. A button lost on both sides before the start stays
invisible until it is refilled.

## Read an alert and do the named fix

`check` prints the same findings once, read-only (exit 0 fine, 1 findings, 2 could not tell).
A finding alerts only after it lasted its threshold and a five-minute recheck still finds it;
`unreachable` waits 18 passes (three hours), since a sleeping Wi-Fi speaker looks dead.

| Finding                                                                | What it means                                                                                                    | What the owner does                                                                                        |
|------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------|
| `short`                                                                | a button the service's copy holds is missing on the speaker, or a button is gone from both since last-known-good | restore the preset, or "Keep ours" in the player; `accept` if it was deliberate                            |
| `account-short`                                                        | the service's copy lost a button the speaker still holds                                                         | restore the service's copy before the next account sync empties the speaker; deleted on purpose: see below |
| `disagrees`                                                            | the service's copy and the speaker hold different stations on a button                                           | settle each button in the player: "Keep ours" or "Take the speaker's"                                      |
| `wedged`                                                               | the speaker answers but is stuck in setup                                                                        | press POWER once, or switch on the wedge repair                                                            |
| `unreachable`                                                          | the speaker did not answer                                                                                       | check its power and network                                                                                |
| `fell-off`                                                             | it points at Bose again, its radio source is not ready, or its account changed or is gone                        | re-run the soundtouch-decloud step the alert names; `accept` a deliberate account move or retired speaker  |
| `clock-reset`                                                          | the clock is far off (a power cut resets it; HTTPS stations then fail)                                           | switch on the clock repair (route A only, needs ssh to the speaker), or soundtouch-decloud's clock step    |
| `station-dead`                                                         | a preset's stream is gone or not audio (checked daily)                                                           | find the station's current stream (soundtouch-decloud `validate`)                                          |
| `service-down`, `no-speakers`, `registry-*`, `device-entry-unreadable` | the AfterTouch service or its configuration                                                                      | look at the AfterTouch container; check `service_url`                                                      |
| `notifier-failing`                                                     | the watchdog's own alerts cannot be delivered                                                                    | check that notifier's settings and server; `test-alert`                                                    |
| `unregistered`, `absolute-location`                                    | reported, never alerted                                                                                          | nothing needed                                                                                             |

**A deliberate change: `accept`.** After a button removed on purpose, a speaker moved to
another account, or a speaker retired, the alert ends with "If a change above was deliberate, run
`soundtouch-watchdog accept`". A button given another station needs no `accept`: it raises
`disagrees` while the speaker and the service's copy differ, and nothing once both hold the new one.
Run `accept --dry-run` first (the old last-known-good is not kept), then `accept`, as the run user.
It takes EVERY completely read speaker as its new last-known-good, not only the one you changed, so
a button another speaker really lost on both sides is accepted with it and never alerted again:
read each `->` line of the dry run and restore what you did not change first. It clears only the
alerts that are a difference against the old last-known-good. It does not clear
`account-short`, `disagrees`, `unreachable` or a clock: those are not differences against
last-known-good.

**A station deleted in the player on purpose** first shows as `account-short` on every speaker of
the account: the service's copy lost the button while the speakers still hold it. That is not
settled by `accept` and is not a setting to edit or mute. Wait until the account sync has removed
the button from the speakers too (`check` no longer lists `account-short`); the watchdog then
reports a `short` "gone from the speaker and the service since last-known-good", which `accept`
settles. With the account repair live, it waits `quiet_s` (180 s) of an unchanged account so a
delete still on its way to the speakers is not reverted; a button every speaker of the account
still holds after that is copied back into the account. If that happened, set
`[watchdog.repair.account] dry_run = true`, restart `serve`, delete the station again, and switch
the repair back to live once it is gone from every speaker.

## Repairs: opt-in, and each starts as a dry run

All are off by default (`[watchdog.repair] enabled = false`, `dry_run = true`); `kinds` picks
which (default `["account-short"]`). A dry run reports what it would do and writes nothing: read
its reports on a healthy site before switching a kind live. `self-check` and the start message
name each kind as live or dry run.

| Kind            | What a repair does                                                                 | Live needs, beside `enabled = true` and the kind in `kinds`                    |
|-----------------|------------------------------------------------------------------------------------|--------------------------------------------------------------------------------|
| `account-short` | copies the speakers' own preset back into the account's copy, one account per pass | `dry_run = false`, `[watchdog.repair.account] dry_run = false`                 |
| `short`         | stores a lost button back on the speaker (listed only beside `account-short`)      | `dry_run = false`, `[watchdog.repair.short] dry_run = false`                   |
| `wedged`        | presses POWER once on a confirmed wedged speaker, one speaker per pass             | `dry_run = false`, `[watchdog.repair.wedged] dry_run = false`                  |
| `clock-reset`   | sets the clock over ssh through the speaker's own ntpd (route A only)              | `dry_run = false` (its own `[watchdog.repair.clock] dry_run` is false already) |

- `disagrees` is never repaired: which station is right is the owner's choice.
- Enabling repair at all, a dry run included, is refused (exit 78) until
  `[watchdog.intervals] pass_deadline_s` (default 300) is longer than one slow pass plus
  `repair_budget_s` (default 150): at least 346 at the defaults. The refusal names the figure.
  A live account or short repair needs a bigger `repair_budget_s` and deadline again, and so does
  the wedge repair, a dry run included, once `clock-reset` is listed too; the default budget covers
  the wedge repair without it. The refusal names those figures too, and the comments in
  `66-watchdog-repair.toml` explain the budget
  (`sudo soundtouch-watchdog config-deploy --target app` writes that file, commented out, into
  `/etc/xdg/soundtouch-watchdog/config.d/`; set your values in `config.toml`).
- With `account-short` listed, repair also needs `[watchdog.repair] speaker_service_url` (the
  service as the SPEAKERS reach it, never loopback) and `alerts.confirm_hold_s` above 0. Each
  preset or POWER kind needs one notifier that carries both its alert and the repair reports.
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

## Exit codes that need an action

| Code | Meaning                                                                                                                       |
|------|-------------------------------------------------------------------------------------------------------------------------------|
| 70   | a pass ran past its deadline; the service manager restarts `serve`                                                            |
| 75   | try again later: the name in `repair.speaker_service_url` did not resolve now, or `serve`'s start message reached no notifier |
| 78   | configuration, or run as the wrong user: no notifier, an unknown key, a state file another user owns. Read the line it prints |

## Common mistakes

| Mistake                                                                | Instead                                                               |
|------------------------------------------------------------------------|-----------------------------------------------------------------------|
| `sudo soundtouch-watchdog accept` or `self-check`                      | run it as the user `serve` runs as; only `install-service` takes root |
| a Windows install with Task Scheduler or a Windows service             | Linux only: route A on a Linux host, or route B in a Linux container  |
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
