# soundtouch-watchdog - design

Status: design validated with the owner on 2026-09-27, section by section. It is built in the
milestones of `docs/plans/2026-09-27-soundtouch-watchdog-implementation.md`; the read-only
`check` (M1) is implemented, alerting (M2) and repair (M3) are not.

Site-specific context that must not reach a public repo (the owner's own installations, their
private monitoring code this generalises, measured figures from them) is in
`docs/plans/2026-09-27-private-context.local.md`. That file is local only and not committed; read
it if it exists on your machine.

## What it is

A service that keeps watching Bose SoundTouch speakers AFTER they have been taken off the dead Bose
cloud and pointed at a self-hosted AfterTouch service
([gesellix/Bose-SoundTouch](https://github.com/gesellix/Bose-SoundTouch)), and tells the owner
when something breaks. It is the sibling of
[soundtouch-decloud](https://github.com/bitranox/soundtouch-decloud), which gets speakers from
broken to working and stops there; this one keeps them working. The AfterTouch maintainer named
this as the part nobody in his project is placed to do, because it has to live with a household
over weeks.

It covers three things the owner asked for:

- **stations going off the air** - a preset whose stream moved or died,
- **restore versus repair** - telling which kind of preset problem this is and what fixes it,
- **the speaker that quietly falls off after an upgrade** - of the service or of anything else.

## Decisions, and why

| Decision                                                      | Why                                                                                                                                                                                                  |
|---------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| An installable service with alerts, plus a skill              | Owners must be told without asking. The skill installs, configures and explains; the service watches.                                                                                                |
| bitranox CLI package from `bitranox_template_py_cli`, PyPI    | House standard: bmk gate, layered config, lib_log_rich, rich-click, CI on Linux, macOS and Windows.                                                                                                  |
| Two install paths: a compose service, and `uv tool` + systemd | The compose service runs beside AfterTouch wherever it runs, Docker Desktop included, from a stock `python:3.13-slim` image running `uvx soundtouch-watchdog serve`: no image of our own to publish. |
| Version 1 checks: stations, presets, fell-off, clock          | All four were chosen. Each alerts; none writes unless repair is switched on.                                                                                                                         |
| Repair is OPT-IN, repair-once                                 | Read-only by default. With `repair.enabled`, the first faulty reading of a repairable kind is repaired once per speaker per 6 h, and every repair is mailed. See "Repair guards".                    |
| Alerts: email AND ntfy push in version 1                      | Email via `btx_lib_mail` (house standard); ntfy needs no SMTP and reaches a phone. Both behind one notifier port.                                                                                    |
| Reference: the service's own copy + last-known-good           | AfterTouch's stored-presets view needs no maintenance; a last-known-good snapshot catches the case where speaker and service lose presets together, and is the repair source.                        |
| One watchdog per AfterTouch service                           | A site has one service; speakers come from the service's own device list, never a hand-kept list.                                                                                                    |
| One long-running `serve` loop for both install paths          | One code path to test; intervals are per check inside the loop.                                                                                                                                      |

Decided against: a skill-only on-demand checkup (cannot notice a slow change), systemd-only (Linux
only, loses Docker Desktop owners), our own container image (an image to build and publish on every
release), push-only alerts (breaks the house mail standard), explicit per-speaker template files as
the reference (every deliberate change becomes an edit or, with repair on, a revert).

## Architecture

Layers follow the template: domain (pure), application (ports and use cases), adapters, composition.

**Domain (pure, no I/O).**

- `Reading`: one speaker at one moment - reachable or not, the four service URLs, the radio
  source state, the account binding, the clock offset, the presets (any of the three location
  forms, decoded to their streams), and the service's stored-copy verdict for it.
- `Finding` kinds, each carrying the fix it names:

| Kind                      | Meaning                                                                                          | Fix it names                                                               | Repairable             |
|---------------------------|--------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------|------------------------|
| `short`                   | speaker answered, a button lacks its preset                                                      | restore, or "Keep ours" in the player                                      | yes                    |
| `account-short`           | speaker complete, the service's stored copy is thin or empty                                     | restore (the speaker PUTs each preset back)                                | yes                    |
| `disagrees`               | stored copy and speaker differ per slot                                                          | "Keep ours" / "Take the speaker's" in the player                           | yes                    |
| `unregistered`            | service files the device under `default`                                                         | nothing: expected where `/info` reports no account (firmware 20)           | no                     |
| `wedged`                  | answers, but will not play (SETUP / INVALID_SOURCE)                                              | press POWER                                                                | no, v1                 |
| `unreachable`             | did not answer                                                                                   | look at power and network                                                  | no                     |
| `fell-off`                | a service URL back on Bose, radio source not READY, or account lost                              | re-run the decloud migration step named                                    | no                     |
| `clock-reset`             | clock far off (resets to 2015 after a power cut; HTTPS stations then fail)                       | the watchdog sets it over ssh (`ntpd -q`); by hand: the decloud clock step | yes (owner 2026-10-16) |
| `station-dead`            | a preset's stream is dead, an HTML page, or not audio                                            | find the station's current stream (decloud `validate`)                     | no                     |
| `service-down`            | the AfterTouch service did not answer                                                            | look at the container                                                      | no                     |
| `device-entry-unreadable` | an entry of the service's device list is not a usable IP address                                 | check that entry in the AfterTouch device list                             | no                     |
| `registry-foreign`        | the BMX registry advertises a host neither the watchdog nor any speaker uses                     | set AfterTouch's `server_url` (see the settings.json fact)                 | no                     |
| `absolute-location`       | a radio preset is stored in the absolute Orion form; informational, it still plays, never alerts | AfterTouch's Health tab quick fix to the relative form                     | no, never              |
| `service-upgraded`        | the service version changed since the last good run                                              | none by itself; it explains other findings in the same pass                | no                     |

- Alert policy: a streak per finding kind per speaker, a threshold per kind, a cooldown after
  alerting, one "recovered" message after an alert. `short` alerts on the first reading;
  `unreachable` needs a long streak.

**Application.** `watch_once` builds the readings, diffs them against last-known-good, applies the
policy, and returns the alerts to send and at most one repair to perform. `serve` loops over it on
per-check intervals (defaults: presets and fell-off every 10 min, clock every 15 min, stations once
a day). Ports: `SpeakerReader`, `ServiceReader`, `StreamProber`, `StateStore`, `Notifier`,
`RepairWriter`, `Clock`.

**Adapters.** Speaker HTTP on port 8090; the AfterTouch API (`/health`, `/api/setup/version`,
`/bmx/registry/v1/services`, `/api/control/devices`, `/api/control/devices/{ip}/stored-presets/`
and its `repair`); a stream prober (decloud's `validate` logic: fetch, classify, follow a playlist one
level); a JSON state store; `EmailNotifier` (btx_lib_mail) and `NtfyNotifier`; the repair writer.

**Config** (lib_layered_config): service URL, intervals, thresholds, SMTP settings, ntfy topic URL
and token, `repair.enabled`.

## One pass, step by step

1. Ask the service for its device list, its version and its BMX registry. If it does not answer,
   raise `service-down` and read speakers from the last known snapshot, so the service's outage
   does not read as every speaker dying. A registry whose `LOCAL_INTERNET_RADIO` or `TUNEIN` base
   names a host:port that neither the configured service URL nor any speaker's `margeURL` uses is
   `registry-foreign`; a base on a Bose cloud host is DNS mode and not judged, and a registry that
   cannot be read is not judged at all.
2. Read every speaker in parallel with bounded timeouts: `/info`, `/presets`, `/sources`,
   `/now_playing`, the `Date` header of its own web server, and its stored-presets view.
   Unanswered is `unreachable`, never `short`.
3. Diff against last-known-good. This is what makes `fell-off` visible: a URL back on the cloud, a
   source no longer READY, a binding lost, a service version changed since the last good run.
4. Apply the policy.
5. Deliver alerts through every configured notifier. A failed delivery does not start the
   cooldown, so it is retried on the next pass.
6. If repair is enabled and a repairable finding stands, perform at most one repair, re-read, and
   report what was done and whether it held.
7. Promote the snapshot to last-known-good only when speaker and service agree and nothing is open.

The station check runs on its own daily clock inside the same loop, from the service's host,
because that is the host that fetches streams on the speakers' behalf.

## Facts the implementation depends on (measured on AfterTouch v0.137.1, and on v0.138.0 where named)

- **Three preset location forms play.** AfterTouch v0.138.0's player writes the relative Orion form
  `/station?data=<blob>`; the speaker prepends the `LOCAL_INTERNET_RADIO` base URL its BMX registry
  advertises (`<svc>/core02/svc-bmx-adapter-orion/prod/orion`). The absolute Orion form
  `http://<svc>:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data=<blob>` still plays;
  AfterTouch's Health tab lists it as information with a quick fix to the relative form
  (`absolute-location`). The older `/custom/v1/playback/<base64url>` also still plays and is still
  on speakers. Read all three by decoding the stream; compare an undecodable Orion location by its
  relative form, as upstream's `CanonicalContentLocation` does. Write the relative form; the
  absolute form only for firmware that cannot resolve a relative location. The byte-exact builder
  is `domain/locations.py`, its golden values generated by running upstream's own
  `BuildOrionLocation` and `RelativeOrionLocation` in Go. An Orion location on a Bose host is an
  unmigrated preset, not ours.
- **The BMX registry names the hosts the speakers use.** `GET /bmx/registry/v1/services` (no
  auth) answers `{"bmx_services": [{"id": {"name": ...}, "baseUrl": ...}, ...]}`. The
  `LOCAL_INTERNET_RADIO` base resolves relative presets and the `TUNEIN` base serves TuneIn. In
  AfterTouch's DNS mode the bases are `https://content.api.bose.io`, legitimately; whether DNS
  mode is on is in `/api/setup/settings` (`dns_enabled`), which the admin gate can close.
- **A persisted `server_url` beats `SERVER_URL`.** AfterTouch keeps `server_url` in
  `/opt/soundtouch/data/settings.json` and prefers it to the `SERVER_URL` environment variable, so a
  cloned container keeps the host of the container it was cloned from. Its registry then
  advertises that host while every speaker still looks migrated (`margeURL` right, radio source
  READY): only the registry shows it.
- **Both adapters answer the same JSON** (`application/json`, keys `artist`, `audio`,
  `imageUrl`, `name`, `streamType`, with `audio.streamUrl`).
- **Preset sharing is account-wide since v0.137.0.** One `storePreset` to one speaker reached every
  speaker of the account within about 10 s. Every repair is therefore account-wide, and every
  repair message must say so.
- **The player caches its view of a speaker.** Right after a write, `stored-presets` can report
  `disagrees` for about a minute; re-read before acting on it.
- **Stored-presets API.** `GET /api/control/devices/{ip}/stored-presets/` returns `rows` (each with
  `index`, `button`, `verdict` such as `ok` or `no-slot`), `unrecallable`, `speaker_count`,
  `disagrees`, `slots` (per-slot `ours` / `theirs`). `POST .../repair` with
  `{"drop": [indices], "expected": <row count seen>}` drops rows and refuses a stale view. The
  player keys devices by IP address, not by device id.
- **Firmware 20 reports no account in `/info`** (`margeAccountUUID` empty) even when bound, and
  never writes presets or recents back, so the service keeps it under `default` and preset sharing
  skips it. That is `unregistered`, expected, never alerted and never repaired.
- **Admin gate.** `/api/setup/*` is open unless `admin_area_auth` is `enabled`; then it needs the
  Management API credentials. A 401 means "configure credentials", reported once.
- **Clock.** A speaker has no working time source and resets to 2015 after a power cut; read its
  clock from `GET :8090/clockTime` (`utcTime`, epoch seconds, no shell needed), judged against the
  wall time of that read, with `watchdog.clock_tolerance_s` (default 3600 s, minimum 60). The
  repair is the one speaker write in the design: `ssh root@<speaker> ntpd -q -n -p <source>`
  (the firmware's OpenSSH accepts root with auth method `none`, so the watchdog holds no
  credential), sources tried in order: the configured `ntp_servers`, the host's default gateway,
  pool.ntp.org. Every ssh call is bounded by a total timeout plus ServerAlive options, because
  `ConnectTimeout` covers only the connect and the banner (an unbounded ssh to a speaker dropping
  off its Wi-Fi hung a site's clock unit until systemd killed it, 2026-10-16).
- **Radio source mounts about 70-80 s after boot.** Never write presets before it is READY.

## Error handling and safety

- Every external call is bounded: timeouts, a byte cap on stream probes, a cap on parallel speaker
  reads. A hang becomes `unreachable`, never a stuck loop.
- Absent is not broken: `unreachable` and `short` keep separate streaks and thresholds, because a
  sleeping WiFi speaker produces a long run of unreadable readings while never being short.
- A service state is not a watchdog fault: the admin-gate 401 and `unregistered` are handled as
  described above.
- **Repair guards**, each with a test that fails when the guard is removed:
  - re-read the precondition in the same pass and refuse if the state moved since the reading;
  - never write while the radio source is not READY;
  - write the relative Orion form (the absolute form only for firmware that cannot resolve it);
    read all three forms;
  - verify the result after writing, never assume it;
  - name account-wide sharing in every repair message;
  - at most one repair per speaker per 6 h, then the ordinary alert instead.
  - The clock repair keeps every guard above except the READY one, which cannot apply: a wrong
    clock is what keeps the radio source from playing, so waiting for READY would wait for ever.
    Its precondition re-read is a fresh `/clockTime` read, and its verify is another one.
- Nothing silent: warnings to stderr, alerts through the notifiers, one structured log line per
  pass; the CLI has `--json` and exit codes 0 fine / 1 findings / 2 could not tell.
- State survives restarts: written atomically (temp file, rename). A corrupt state file is
  reported and replaced, never a crash loop.
- Secrets come from environment variables or a 0600 config file, never argv; every log event goes
  through lib_log_rich's scrubber.

## Install and the skill

- **Compose:** one service beside AfterTouch, `python:3.13-slim` running
  `uvx soundtouch-watchdog serve`, host networking where AfterTouch uses it, a small named volume
  for state, config by environment and a mounted file.
- **Linux:** `uv tool install soundtouch-watchdog`; the CLI writes its own systemd unit
  (`install-service`) with an explicit run user and file modes, verified as that user.
- **The skill** (`skills/soundtouch-watchdog/SKILL.md`; the repo is its own plugin marketplace)
  walks an owner through: choosing the path, SMTP and ntfy setup with a test alert, making sure
  the first run is a good one (it becomes last-known-good), reading an alert and doing the named
  fix, `accept` after a deliberate preset change, and switching repair on or off. It points to
  soundtouch-decloud for anything that is really migration.

## Testing

- Real bodies as fixtures: `/presets` in all three forms and mixed, stored-presets JSON with `no-slot`
  rows and with `disagrees`, firmware-20 `/info` with the empty account, a Bose-host Orion
  location, a 2015 `Date` header. Each finding kind gets a body that produces it and one that must
  not.
- Inject at the ports: `watch_once` runs against in-process fake speakers and a fake service serving
  those bodies, end to end, with no monkeypatching of our own code.
- The alert policy is replayed against real journals of an existing guard and must reproduce its
  correct alerts and its silences; thresholds are measured, not chosen.
- Repair is RED-first, one failing test per guard.
- Gate: `make test` (bmk: ruff, pyright strict, import-linter, pytest); CI on Linux, macOS and
  Windows.
- Live before release: read-only for several days at one site next to its existing guard,
  comparing findings; then one deliberate repair on one speaker, with the owner's go-ahead.
- The skill is written with `bitranox:meta-skill-writer`: baseline first, skill, baseline again.

## Release

GitHub repo `bitranox/soundtouch-watchdog`, created only with the owner's confirmation; branch
protection on the default branch (it is a marketplace); a plugin version bump on every shipped
change; PyPI through `make release` once the live week is clean.

## Open questions for the plan

- The ntfy topic can be public (ntfy.sh) or self-hosted: the skill must warn that a public topic is
  readable by anyone who guesses it, and prefer a token or a self-hosted server.
- `wedged` repair (a POWER press) stays out of version 1: POWER is a toggle and pressing it at a
  healthy speaker turns it off.
- The template's generic docs (README, INSTALL, CONFIG, ai-transparency) still describe the
  template and must be rewritten for this project; check the licence claim in each against
  `LICENSE` and `pyproject.toml`.
