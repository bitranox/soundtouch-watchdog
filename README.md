# soundtouch-watchdog

<!-- Badges -->
[![CI](https://github.com/bitranox/soundtouch-watchdog/actions/workflows/default_cicd_public.yml/badge.svg)](https://github.com/bitranox/soundtouch-watchdog/actions/workflows/default_cicd_public.yml)
[![CodeQL](https://github.com/bitranox/soundtouch-watchdog/actions/workflows/codeql.yml/badge.svg)](https://github.com/bitranox/soundtouch-watchdog/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/bitranox/soundtouch-watchdog/blob/main/LICENSE)
[![Open in Codespaces](https://img.shields.io/badge/Codespaces-Open-blue?logo=github&logoColor=white&style=flat-square)](https://codespaces.new/bitranox/soundtouch-watchdog?quickstart=1)
[![PyPI](https://img.shields.io/pypi/v/soundtouch-watchdog.svg)](https://pypi.org/project/soundtouch-watchdog/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/soundtouch-watchdog.svg)](https://pypi.org/project/soundtouch-watchdog/)
[![Code Style: Ruff](https://img.shields.io/badge/Code%20Style-Ruff-46A3FF?logo=ruff&labelColor=000)](https://docs.astral.sh/ruff/)
[![codecov](https://codecov.io/gh/bitranox/soundtouch-watchdog/branch/main/graph/badge.svg)](https://app.codecov.io/gh/bitranox/soundtouch-watchdog/tree/main)
[![Maintainability](https://qlty.sh/badges/041ba2c1-37d6-40bb-85a0-ec5a8a0aca0c/maintainability.svg)](https://qlty.sh/gh/bitranox/projects/soundtouch-watchdog)
[![security: bandit](https://img.shields.io/badge/security-bandit-yellow.svg)](https://github.com/PyCQA/bandit)

Bose has switched off the SoundTouch cloud. If you moved your speakers to a self-hosted
[AfterTouch](https://github.com/gesellix/Bose-SoundTouch) service, they play again, but things still
break quietly afterwards. A preset disappears. A radio station moves its stream. A power cut sets a
speaker's clock back to 2015, or a speaker goes back to the dead Bose servers after an update. You
notice when somebody presses a button and nothing plays.

`soundtouch-watchdog` checks the speakers and the service every ten minutes and sends you a mail or a
push message when something is wrong, with what to do about it. Getting the speakers off the Bose
cloud in the first place is the job of its sibling,
[soundtouch-decloud](https://github.com/bitranox/soundtouch-decloud).

## What you can use it for

- Hear about a missing preset, a dead station or a silent speaker before the family does:
  [what it checks](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/alerts.md#what-it-checks).
- Look at the whole site once, by hand or from a script, without changing anything:
  [`check`](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/usage.md#check).
- See which speaker has poor Wi-Fi, with signal, dropouts, channels and access points of the last week:
  [Wi-Fi sampling](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md#wi-fi-sampling).
- Let it put back lost presets, set a wrong clock or wake a stuck speaker by itself:
  [the repairs](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/alerts.md#the-repairs).
- Show the state of the speakers in another program, which asks the running watchdog over a
  [status socket](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/protocol.md).

## What it does

- It runs as a systemd service or a Docker container next to AfterTouch.
- It reads every speaker's presets, sources, clock and playback, compares them with what the service
  holds, and once a day probes the stream behind every preset.
- It alerts by email, ntfy or both, in English, German, Spanish, French, Italian or Russian. A fault has
  to last before it counts, and an open one is repeated at most every six hours.
- It changes nothing on a speaker or the service unless you switch a repair on. Every repair starts as a
  dry run that only says what it would do.
- It watches itself: it says so when its own alerts cannot be delivered, and can ping a service such as
  healthchecks.io that raises the alarm when the watchdog is gone.

It needs Linux and an AfterTouch service that is already running. It does not work with speakers that
still use the Bose servers.

## Quick start

With [uv](https://docs.astral.sh/uv/) installed (uv brings Python 3.15 along):

```bash
uv tool install --managed-python --python 3.15 --exclude-newer "7 days" --exclude-newer-package "soundtouch-watchdog=false" --exclude-newer-package "btx-lib-mail=false" --exclude-newer-package "lib-cli-exit-tools=false" --exclude-newer-package "lib-layered-config=false" --exclude-newer-package "lib-log-rich=false" soundtouch-watchdog
soundtouch-watchdog mail-preview --out ./preview
```

The second command needs no speaker and no configuration. It writes one page for each kind of mail you
could get and prints their names, so you can look at them in a browser:

```text
preview/alerts.html
preview/recoveries.html
preview/first-pass-summary.html
preview/start.html
```

(and 16 more). [Pictures of these mails](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/mail-previews.md) show them without
installing anything. Then look at your own speakers, with the address of your AfterTouch service. This only
reads:

```bash
soundtouch-watchdog --set watchdog.service_url=http://192.0.2.10:8000 check
```

The install line skips releases younger than a week, except this project's own packages, so that a
hijacked dependency has time to be found. [INSTALL.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md)
explains it, and shows how to
[run the watchdog as a service](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md#running-as-a-service).

## Claude Code skill

The repository is also a Claude Code plugin. Its skill helps Claude install and configure the watchdog,
read its alerts and switch its repairs on:

```text
/plugin marketplace add bitranox/soundtouch-watchdog
/plugin install soundtouch-watchdog@soundtouch-watchdog
```

## Documentation

- [Installation, and running it as a service](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md)
- [What it checks, how it alerts, what it repairs](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/alerts.md)
- [What the mails look like](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/mail-previews.md)
- [Command line: commands, options, exit codes](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/usage.md)
- [Configuration](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md), with the pages people look for most:
  [which mails you get](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md#messages-which-notifier-is-sent-what),
  [setting up the mail server](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md#email-the-email-section),
  [changing settings without a file](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md#changing-settings-without-a-file)
- [Python API](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/library.md)
- [Status socket protocol](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/protocol.md)
- [Changelog](https://github.com/bitranox/soundtouch-watchdog/blob/main/CHANGELOG.md)
- [AI stance](https://github.com/bitranox/soundtouch-watchdog/blob/main/ai-stance.md)
- [AI transparency](https://github.com/bitranox/soundtouch-watchdog/blob/main/ai-transparency.md)
- [Security](https://github.com/bitranox/soundtouch-watchdog/blob/main/SECURITY.md)
- [Contributing](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONTRIBUTING.md)
- [Development handbook](https://github.com/bitranox/soundtouch-watchdog/blob/main/DEVELOPMENT.md)
- [Module reference](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/systemdesign/module_reference.md)

Explore the code: [architecture diagram](https://gitdiagram.com/bitranox/soundtouch-watchdog)
(GitDiagram). It is made by the AI of a third party and may contain errors.

## License

[MIT](https://github.com/bitranox/soundtouch-watchdog/blob/main/LICENSE).
