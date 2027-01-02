---
name: soundtouch-watchdog
description: Use when Bose SoundTouch speakers already run on a self-hosted AfterTouch service and need watching - installing (uv, needed packages), updating, uninstalling or configuring soundtouch-watchdog (systemd install-service or Docker Compose), mail server settings, no mail arriving or too many, ntfy alerts, a dead-man heartbeat, reading an alert such as short, account-short, disagrees, wedged, unreachable, wifi-link, fell-off, clock-reset or station-dead, the daily Wi-Fi report (signal, dropouts, `wifi report`), accepting a deliberate preset change, switching on the preset, wedge or clock repair, a speaker under "repair held", repair latched off, a status page or SoundTouch Zone Master that needs the speakers' state, or a watchdog command that exits 75 or 78.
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
(exit 78), not ignored.

This page names two manuals,
[INSTALL.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md) and
[CONFIG.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md), and the
example files in
[docs/examples](https://github.com/bitranox/soundtouch-watchdog/tree/main/docs/examples).

## Reference pages

| You need | Page |
|---|---|
| installing uv, the Python libraries, the system packages (ssh, `ip`), route A (systemd) and route B (Compose) step by step, a second site, a config edit and restart, updating, a daily update, going back, uninstalling, use as a library | `references/install.md` |
| every `[email]` key (servers, TLS, login, several recipients), Gmail or a local relay, where the password goes, ntfy, the heartbeat, which messages are sent and how often, too many mails, muting, the language, the time of the daily Wi-Fi report, `settings`, "no mail arrives" | `references/messages.md` |
| a finding such as `short`, `wedged`, `wifi-link` or `fell-off`, `accept`, a deleted station, a retired speaker | `references/alerts.md` |
| switching on the preset, wedge or clock repair, dry run, "repair held", repair latched off, `release-speaker`, ssh logins on the speakers | `references/repairs.md` |
| a status page or another program that reads the speakers' state, SoundTouch Zone Master | `references/status-socket.md` |

Use the Read tool to load referenced files identified as relevant for full details.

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
owner makes the fix. The four repairs are opt-in and each starts as a dry run
(`references/repairs.md`).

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

**Route A in short** (each step with its commands: `references/install.md`):

1. When `uv --version` finds none, install uv: `curl -LsSf https://astral.sh/uv/install.sh | sh`. uv brings Python 3.15 and every
   Python library by itself, in a directory of its own; the system's Python stays untouched.
2. Only for the clock repair or Wi-Fi sampling: `sudo apt-get install openssh-client iproute2` (`ip`,
   from `iproute2`, only the clock repair needs). Nothing else has to be installed.
3. Install the watchdog outside every home directory:

   ```bash
   sudo env UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools \
     UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 \
     "$(command -v uv)" tool install --python 3.15 soundtouch-watchdog
   ```

4. Create the run user and group, and write `/etc/xdg/soundtouch-watchdog/config.toml` with the
   AfterTouch URL and the mail settings (next section).
5. Refill the presets, run `check` until it exits 0, then `sudo soundtouch-watchdog install-service`.
6. Run `test-alert` and `self-check` as the run user: both exit 0.

**Ideally it ends up next to SoundTouch Zone Master.**
[soundtouch-zonemaster](https://github.com/bitranox/soundtouch-zonemaster) plays one source on
several speakers and has a web page for stations and zones. The watchdog needs nothing from it and
runs alone today; both fit on the same small Linux box. The goal is that the zone master's page
shows the watchdog's findings and changes its mail settings. The watchdog's side of that, the status
socket, exists (`references/status-socket.md`); the page in the zone master does not yet, so do not
promise it to an owner.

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

Use `smtp_hosts` with port 587: the connection is switched to TLS with STARTTLS (on by default).
Port 465 (TLS from the first byte) is not supported. `smtp_username` and `smtp_password` can be
left out for a relay that asks for no login. Then prove the delivery as the run user with
`test-alert`. By default a mail comes only when there is trouble, or its end, so no mail on a healthy
day is right. Every mail setting is in `references/messages.md`.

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

## Read an alert

Each alert names the finding and its fix. What each finding means, when it alerts, and when
`accept` is the right answer is in `references/alerts.md`. `check` prints the same findings now,
read-only.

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
