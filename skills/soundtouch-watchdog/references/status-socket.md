# Status for another program, and SoundTouch Zone Master

Part of the `soundtouch-watchdog` skill: [SKILL.md](../SKILL.md). The mail settings that such a
program can change are in [messages.md](messages.md), "Mail levels and the language can be changed".

**SoundTouch Zone Master** ([soundtouch-zonemaster](https://github.com/bitranox/soundtouch-zonemaster))
is the program this socket is meant for first: its web page is to show the findings and the Wi-Fi of
each speaker and to change the mail settings. That page is not built yet. Until it is, the watchdog
works alone with mail and ntfy. To be ready for it on one host, install both there, route A for
the watchdog, and give the zone master's user the group below.

- **A program that shows the speakers, such as a status page, asks the running `serve`** over a
  Unix socket, one JSON line per question: how the site stands, each speaker's Wi-Fi now, and its
  Wi-Fi over a day, week or month (Wi-Fi only with `[watchdog.wifi] enabled` on, which needs an ssh
  login on the speakers: CONFIG.md, "Wi-Fi sampling"). Nothing asked there reaches a speaker; it can
  change the mail settings (messages.md). Asking for the state and the Wi-Fi now every 10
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
