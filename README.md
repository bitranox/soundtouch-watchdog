# soundtouch_watchdog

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


`soundtouch-watchdog` keeps an eye on Bose SoundTouch speakers after they have been moved off
Bose's shut-down cloud onto a self-hosted [AfterTouch](https://github.com/gesellix/Bose-SoundTouch)
service, and tells you when something breaks. Getting the speakers working again is the job of its
sibling, [soundtouch-decloud](https://github.com/bitranox/soundtouch-decloud). This tool makes sure
they stay working: presets that vanish, a radio station that went off the air, a speaker that
quietly slipped back to the dead Bose servers after an update, a clock reset by a power cut.

## What it does

`soundtouch-watchdog serve` runs as a systemd service next to AfterTouch. Every 10 minutes it:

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

Out of the box it is strictly read-only: it never writes to a speaker or to the service. Every
alert says what is wrong and what fixes it, and you make the fix. Four repairs are opt-in. With the
preset repair switched on, a button the service's copy of an account lost while every speaker of
the account still holds it is copied back from the speaker, at most one account per pass, and a
later pass checks that it held; a repair that did not hold switches the preset repair off until
you run `repair-reset`. See CONFIG.md, "Repair: the account (presets)". With the short repair
switched on beside it, a button a speaker lost is stored back on the speaker itself, from the
service's copy or, when that lost it too, from the account's other speakers; see CONFIG.md,
"Repair: a speaker short of a button (store)". With the clock repair switched on, a speaker whose
clock a power cut reset is set right over ssh (by the speaker's own ntpd) and checked with a fresh
read. Each speaker is tried at most once in six hours by default; one that ssh cannot reach at all
is tried again on every pass, but reported to you at most once in six hours. Every attempt is
logged. By default you are told of a repair that failed and of what a dry run would do, and not of a
repair that worked. It starts as a dry run that only says what it would do; see CONFIG.md,
"Repair: the speaker clock".
With the wedge repair switched on, a speaker that answers but is stuck in setup is pressed POWER
once, only after two reads 5 s apart both find it stuck, at most one speaker per pass; a speaker
that wakes into playback switches the preset and POWER-press repairs off until you run
`repair-reset` (the clock repair keeps running), and one the press did not clear is not pressed
again until you restart it and run `release-speaker <device id>`. See
CONFIG.md, "Repair: a wedged speaker (POWER)". Every repair starts as a dry run.

### How it alerts

- It sends email, ntfy push messages, or both; every message goes through each notifier
  configured.
- A blip does not raise an alarm: a finding has to be seen on several passes in a row before it
  alerts. Most need one to three; `unreachable` needs 18 (three hours), because a speaker that
  sleeps on WiFi looks exactly like a dead one for a while. All thresholds are settings.
- Unreachable speakers alert one by one, or, with `[watchdog.alerts] unreachable_scope = "site"`,
  as one alert for the whole site that names every speaker away at the time (see CONFIG.md).
- When an alert falls due, the watchdog waits five minutes and reads again; if the fault is gone,
  no alert goes out.
- An open fault is repeated at most every six hours, and you get a recovery message when it clears.
- Each message has three levels per notifier: always, only when something is wrong (the default), or
  never. See CONFIG.md, "Messages".
- Every message can be sent in English, German, Spanish, French, Italian or Russian: one setting,
  `[watchdog.messages] language`. The log and the command line are English.
- With Wi-Fi sampling on (off by default), a daily report shows each speaker's signal, dropouts,
  channels and access points over the last week, as charts in the mail. By default the mail comes
  only when something was wrong; `wifi_report = "always"` sends it every day. A speaker that lost
  more than 20 minutes of the last hour is alerted as `wifi-link`, long before `unreachable` would
  be. See CONFIG.md, "Wi-Fi sampling".
- It watches itself: a start message when it was down for more than an hour (saying how long), an
  optional heartbeat ping to a dead-man service such as healthchecks.io, and the `notifier-failing`
  finding when its own alerts cannot be delivered.

### What it checks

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

### The commands

| Command                    | What it is for                                                                                                                                                                                                                                                         |
|----------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `check`                    | read everything once and print what is wrong; read-only. Exit 0 fine, 1 findings, 2 could not tell, 75 try again later (the resolver could not answer for `repair.speaker_service_url` and nothing it checks before it runs is wrong; it did not run), 78 config error |
| `serve`                    | the watchdog itself: run until stopped, a pass every 10 minutes, the streams daily, alerts as they fall due; answers other programs on the status socket                                                                                                               |
| `accept`                   | after a deliberate change (new presets, a retired speaker): take the current state as the new last-known-good                                                                                                                                                          |
| `test-alert`               | send one labelled test message through every notifier                                                                                                                                                                                                                  |
| `wifi`                     | `wifi report`: print the Wi-Fi report of any stored days (`--days N`, `--since DATE`, `--json`)                                                                                                                                                                        |
| `mail-preview`             | write every kind of mail as an HTML page to look at (`--out DIR`, in another language with `--language`), or mail the worst case to the configured recipients (`--send`)                                                                                               |
| `settings`                 | see and change the level of each mail, their language, the muted alert kinds and the time of the Wi-Fi report without editing a file (`settings list`, `set`, `reset`, `--json`)                                                                                       |
| `self-check`               | check that this user and configuration can run `serve`, and summarise the state: last pass, open alerts, each repair kind's mode, the preset repair's latch, where the status socket is configured to be                                                               |
| `repair`                   | repair one speaker's account (presets) now, as a pass would (`--speaker <id or address>`, `--dry-run`)                                                                                                                                                                 |
| `repair-reset`             | switch the preset repair back on after a repair latched it off; keeps every repair record                                                                                                                                                                              |
| `release-speaker`          | after you restarted a speaker a POWER press did not clear: let the wedge repair press it again (`release-speaker <device id>`)                                                                                                                                         |
| `install-service`          | install `serve` as a systemd service and verify it as the user it runs as                                                                                                                                                                                              |
| `config`                   | show the merged configuration and where each value came from                                                                                                                                                                                                           |
| `config-deploy`            | write the shipped configuration files, every value commented out and explained, into the app, host or user layer (`--target`)                                                                                                                                          |
| `config-generate-examples` | write small generic example files that show where each configuration layer's file goes (`--destination DIR`); they hold none of this tool's settings                                                                                                                   |
| `info`                     | print the installed version, the homepage and the command's name                                                                                                                                                                                                       |
| `send-email`               | send one mail through the `[email]` settings (`--subject`, `--body`, attachments)                                                                                                                                                                                      |
| `send-notification`        | send one plain-text mail through the `[email]` settings (`--subject`, `--message`)                                                                                                                                                                                     |


### Exit codes

Every command exits with one of these codes (`adapters/cli/exit_codes.py`). What 0, 1 and 2 mean
for one watchdog command, such as `check` or `accept`, is in its `--help`.

| Code | Name | Usage |
|---|---|---|
| 0 | `SUCCESS` | Command completed successfully |
| 1 | `GENERAL_ERROR` | The answer is no, such as findings in `check`; for the configuration and mail commands, a general failure |
| 2 | `FILE_NOT_FOUND` | Attachment or file not found; an unexpected error; also click's usage error (bad option value, malformed `--set`, invalid `--profile` name) |
| 13 | `PERMISSION_DENIED` | Cannot write to target directory |
| 22 | `INVALID_ARGUMENT` | Invalid CLI argument or section not found |
| 69 | `SMTP_FAILURE` | SMTP delivery failed |
| 70 | `PAST_DEADLINE` | A pass, or the look-up of the status socket's group, ran past its deadline (`serve`, or `accept`, `repair`, `repair-reset` or `release-speaker` holding the state lock) |
| 75 | `TEMPORARY_FAILURE` | `serve`'s start message reached no notifier, or the resolver could not answer for `repair.speaker_service_url` and nothing the command checks before it runs is wrong (the command did not run, so a problem only its run finds waits for the retry; the `settings` commands need no lookup and run all the same); a later start may succeed |
| 77 | `ATTACHMENT_REFUSED` | Attachment refused by btx_lib_mail's security checks (blocked extension or directory, symlink, size, ...) |
| 78 | `CONFIG_ERROR` | Configuration missing, not loadable or invalid |
| 110 | `TIMEOUT` | Operation timed out |
| 130 | `SIGNAL_INT` | Interrupted (SIGINT/Ctrl+C) |
| 141 | `BROKEN_PIPE` | Output pipe closed |
| 143 | `SIGNAL_TERM` | Terminated (SIGTERM) |

### Platform: Linux, Python 3.15

- `soundtouch-watchdog` runs on **Linux** only (a systemd service, or the Docker Compose example).
- It needs **Python 3.15** (`requires-python = ">=3.15"`). uv downloads a 3.15 interpreter for
  it when the machine has none: every install line below passes `--python 3.15`.
- Runtime dependencies are declared with >= floors in pyproject.toml. Dev
  dependencies (pytest, ruff, pyright, bandit, etc.) are declared the same way.
- CI runs on GitHub's `ubuntu-latest` runner image with CPython 3.15.

---

## Install - recommended via uv

[uv](https://docs.astral.sh/uv/) is an ultrafast Python package manager written in Rust (10-20x faster than pip/poetry).

### Install uv (if not already installed)

Install uv first, as [uv's own install page](https://docs.astral.sh/uv/getting-started/installation/)
describes for your system, then check that it runs:

```bash
uv --version
```

### One-shot run (no install needed)

```bash
uvx --python 3.15 soundtouch-watchdog@latest --help
```

### Persistent install as CLI tool

```bash
# One-time install from PyPI (isolated environment, added to PATH); uv downloads Python 3.15
# if the machine has none
uv tool install --python 3.15 soundtouch-watchdog
# or from the git repository
uv tool install --python 3.15 --from "git+https://github.com/bitranox/soundtouch-watchdog.git" soundtouch-watchdog
# Update (requires network)
uv tool upgrade soundtouch-watchdog
# Run
soundtouch-watchdog --help
```

### Install as project dependency

```bash
uv venv --python 3.15 && source .venv/bin/activate
uv pip install soundtouch-watchdog
```

For alternative install paths (pip, pipx, source builds, etc.), see
[INSTALL.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md). All supported methods register both the
`soundtouch_watchdog` and `soundtouch-watchdog` commands on your PATH.

### Why we recommend uv: supply-chain protection

This repository commits a `uv.lock`. It pins every package the project needs, transitive
dependencies included, to an exact version and to the hashes of that version's files. The
`exclude-newer` setting under `[tool.uv]` in `pyproject.toml` adds a cooldown: uv leaves any
release younger than that out of the lock. CI installs from the lock, so a hijacked release that
gets pulled again within the cooldown never reaches our builds, and a file whose hash does not
match is refused.

That protection stays in this repository. The installable package declares only lower bounds
(`>=`) for its dependencies, so a plain `pip install` takes the newest release of every transitive
dependency at the moment you run it. If one of them was hijacked an hour earlier, you get the
hijacked version. `pipx install` and `uv tool install` without options do the same.

To install the command line tool with a cooldown of your own (uv then skips any release younger
than 7 days, transitive ones included):

```bash
cat > cooldown.toml <<'EOF'
exclude-newer = "7 days"

[exclude-newer-package]
soundtouch-watchdog = false
btx-lib-mail = false
lib-cli-exit-tools = false
lib-layered-config = false
lib-log-rich = false
EOF
uv tool install --python 3.15 --config-file cooldown.toml soundtouch-watchdog
```

The `[exclude-newer-package]` table exempts this tool and the four libraries of ours it is built on
from the cooldown. A new release of the watchdog often needs a new release of one of them, so without
that table uv quietly installs an old version of the watchdog instead. uv stores these settings with
the installed tool, so `uv tool upgrade soundtouch-watchdog` keeps them and `cooldown.toml` can be
deleted afterwards.

To run the exact tree our CI tests:

```bash
git clone https://github.com/bitranox/soundtouch-watchdog.git && cd soundtouch-watchdog && uv sync --locked && uv run soundtouch-watchdog --help
```

If you depend on soundtouch-watchdog in your own project, give that project the same cooldown (7
days here, as an example) and commit the `uv.lock` that `uv add soundtouch-watchdog` writes:

```toml
[tool.uv]
exclude-newer = "7 days"
```

---

## Configuration

See [CONFIG.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONFIG.md) for detailed documentation on the layered configuration system, including precedence rules, profile support, and customization best practices.

---

## Running as a service

`soundtouch-watchdog` is a daemon (`serve`), not a one-shot command: see [INSTALL.md, "Running as
a service"](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md#running-as-a-service) for the two supported routes once it is installed
and configured - `install-service` on systemd, or the Docker Compose example at
[`docs/examples/compose.yaml`](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/examples/compose.yaml).

---

## Claude Code skill

This repository is also a Claude Code plugin with one skill, which helps Claude install and
configure the watchdog, read its alerts and switch its repairs on. Install it in Claude Code with:

```
/plugin marketplace add bitranox/soundtouch-watchdog
/plugin install soundtouch-watchdog
```

## Quick Start

```bash
# Install (uv downloads Python 3.15 if the machine has none)
uv tool install --python 3.15 soundtouch-watchdog

# Verify
soundtouch-watchdog --version

# deploy config files (--target app or host needs sudo), then set watchdog.service_url and a
# notifier (see CONFIG.md)
soundtouch-watchdog config-deploy --target app

# Read the site once and see what is wrong (read-only)
soundtouch-watchdog check
soundtouch-watchdog config
```

---

## Usage

The CLI leverages [rich-click](https://github.com/ewels/rich-click) so help output, validation errors, and prompts render with Rich styling while keeping the familiar click ergonomics.

### Available Commands

```bash
# Display package information
soundtouch-watchdog info

# Configuration management
soundtouch-watchdog config                         # Show current configuration
soundtouch-watchdog config --format json           # Show as JSON
soundtouch-watchdog config --section lib_log_rich  # Show specific section
soundtouch-watchdog config --profile production    # Use a named profile

# Deploy configuration templates to target directories
# Without profile:
soundtouch-watchdog config-deploy --target app    # -> /etc/xdg/{slug}/config.toml
soundtouch-watchdog config-deploy --target host   # -> /etc/xdg/{slug}/hosts/{hostname}.toml
soundtouch-watchdog config-deploy --target user   # -> ~/.config/{slug}/config.toml

# With profile:
soundtouch-watchdog config-deploy --target app --profile production   # -> /etc/xdg/{slug}/profile/production/config.toml
soundtouch-watchdog config-deploy --target host --profile production  # -> /etc/xdg/{slug}/profile/production/hosts/{hostname}.toml
soundtouch-watchdog config-deploy --target user --profile production  # -> ~/.config/{slug}/profile/production/config.toml

# With custom permissions (POSIX only):
soundtouch-watchdog config-deploy --target user --file-mode 640       # Files with rw-r----- (640)
soundtouch-watchdog config-deploy --target user --dir-mode 750        # Directories with rwxr-x--- (750)
soundtouch-watchdog config-deploy --target app --no-permissions       # Skip permission setting (use umask)

# Profile names: alphanumeric, hyphens, underscores; max 64 chars; must start with letter/digit
# See CONFIG.md for full validation rules

# Write small generic example files (not this tool's settings: config-deploy writes those)
soundtouch-watchdog config-generate-examples --destination ./examples

# Load configuration from an explicit .env file (skips upward directory search)
soundtouch-watchdog --env-file /path/to/.env config
soundtouch-watchdog --env-file ./environments/production.env send-notification ...

# Override configuration at runtime (repeatable --set)
soundtouch-watchdog --set lib_log_rich.console_level=DEBUG config
soundtouch-watchdog --set email.smtp_hosts='["smtp.example.com:587"]' config --format json

# One read-only pass with debug logging
soundtouch-watchdog --set lib_log_rich.console_level=DEBUG check

# Send email
soundtouch-watchdog send-email \
    --to recipient@example.com \
    --subject "Test Email" \
    --body "Hello from bitranox!"

# Send email with HTML body and attachments
soundtouch-watchdog send-email \
    --to recipient@example.com \
    --subject "Monthly Report" \
    --body "See attached." \
    --body-html "<h1>Report</h1><p>Details in the PDF.</p>" \
    --attachment report.pdf

# Send plain-text notification
soundtouch-watchdog send-notification \
    --to ops@example.com \
    --subject "Deploy OK" \
    --message "Application deployed successfully"

# All commands work with any entry point
python -m soundtouch_watchdog info
uvx --python 3.15 soundtouch-watchdog info
```

---

### Email Sending

The application includes email sending capabilities via [btx-lib-mail](https://pypi.org/project/btx-lib-mail/), supporting both simple notifications and rich HTML emails with attachments.

#### Email Configuration

Configure email settings via environment variables, `.env` file, or configuration files:

**Environment Variables:**

Environment variables use the format: `<PREFIX>___<SECTION>__<KEY>=value`
- Triple underscore (`___`) separates PREFIX from SECTION
- Double underscore (`__`) separates SECTION from KEY

```bash
# A list is a JSON array; a comma-separated value would be ONE host string
export SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_HOSTS='["smtp.gmail.com:587","smtp.backup.com:587"]'
export SOUNDTOUCH_WATCHDOG___EMAIL__FROM_ADDRESS="alerts@myapp.com"
export SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_USERNAME="your-email@gmail.com"
export SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_PASSWORD="your-app-password"
export SOUNDTOUCH_WATCHDOG___EMAIL__USE_STARTTLS="true"
export SOUNDTOUCH_WATCHDOG___EMAIL__TIMEOUT="60.0"
```

**Configuration File**:
```toml
[email]
smtp_hosts = ["smtp.gmail.com:587", "smtp.backup.com:587"]  # Fallback to backup if primary fails
from_address = "alerts@myapp.com"
smtp_username = "myuser@gmail.com"
smtp_password = "secret_password"  # Consider using environment variables for sensitive data
use_starttls = true
starttls_verify = true   # false accepts any certificate: only for a known internal relay
timeout = 60.0
# local_hostname = "mail.example.com"   # EHLO name; set it where reverse DNS is slow
# delivery_deadline = 300               # upper bound in seconds for one SMTP session; 0 = none
```

A key `[email]` or `[email.attachments]` does not know is refused (exit 78,
`email.<key>: unknown key`), whichever layer it comes from, so a typo cannot leave a setting at
its default.

**`.env` File:** the short `<SECTION>__<KEY>` names, without the `SOUNDTOUCH_WATCHDOG___` prefix
(a prefixed name in a `.env` file is not an error, it is filed under a section nobody reads):
```dotenv
# Email configuration for local testing
EMAIL__SMTP_HOSTS=["smtp.gmail.com:587"]
EMAIL__FROM_ADDRESS=noreply@example.com
```

#### Gmail Configuration Example

For Gmail, create an [App Password](https://support.google.com/accounts/answer/185833) instead of using your account password.
In a `.env` file (no prefix in .env; a prefixed key is not recognised):

```bash
EMAIL__SMTP_HOSTS=["smtp.gmail.com:587"]
EMAIL__FROM_ADDRESS=your-email@gmail.com
EMAIL__SMTP_USERNAME=your-email@gmail.com
EMAIL__SMTP_PASSWORD=your-16-char-app-password
```

or as environment variables (these need the prefix):

```bash
export SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_HOSTS='["smtp.gmail.com:587"]'
export SOUNDTOUCH_WATCHDOG___EMAIL__FROM_ADDRESS=your-email@gmail.com
export SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_USERNAME=your-email@gmail.com
export SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_PASSWORD=your-16-char-app-password
```

#### Send Simple Email

```bash
# Send basic email to one recipient
soundtouch-watchdog send-email \
    --to recipient@example.com \
    --subject "Test Email" \
    --body "Hello from bitranox!"

# Send to multiple recipients
soundtouch-watchdog send-email \
    --to user1@example.com \
    --to user2@example.com \
    --subject "Team Update" \
    --body "Please review the latest changes"
```

#### Send HTML Email with Attachments

```bash
soundtouch-watchdog send-email \
    --to recipient@example.com \
    --subject "Monthly Report" \
    --body "Please find the monthly report attached." \
    --body-html "<h1>Monthly Report</h1><p>See attached PDF for details.</p>" \
    --attachment report.pdf \
    --attachment data.csv
```

#### Send Notifications

For simple plain-text notifications, use the convenience command:

```bash
# Single recipient
soundtouch-watchdog send-notification \
    --to ops@example.com \
    --subject "Deployment Success" \
    --message "Application deployed successfully to production at $(date)"

# Multiple recipients
soundtouch-watchdog send-notification \
    --to admin1@example.com \
    --to admin2@example.com \
    --subject "System Alert" \
    --message "Database backup completed successfully"
```

#### Programmatic Email Usage

```python
from pydantic import SecretStr

from soundtouch_watchdog.adapters.email.sender import EmailConfig
from soundtouch_watchdog.composition import send_email, send_notification

# Configure email. EmailConfig is a btx_lib_mail ConfMail, so in Python the fields use the
# library's names (smtphosts, smtp_use_starttls, smtp_timeout, smtp_starttls_verify,
# smtp_local_hostname, smtp_delivery_deadline); configuration files keep their keys (smtp_hosts,
# use_starttls, timeout, starttls_verify, local_hostname, delivery_deadline). smtp_password is a SecretStr: it prints as
# '**********' in logs, reprs and dumps, and config.smtp_password.get_secret_value() returns
# the plain text.
config = EmailConfig(
    smtphosts=["smtp.gmail.com:587"],
    from_address="alerts@myapp.com",
    smtp_username="myuser@gmail.com",
    smtp_password=SecretStr("app-password"),
    smtp_timeout=60.0,
)

# Send simple email
send_email(
    config=config,
    recipients="recipient@example.com",
    subject="Test Email",
    body="Hello from Python!",
)

# Send email with HTML and attachments
from pathlib import Path

send_email(
    config=config,
    recipients=["user1@example.com", "user2@example.com"],
    subject="Report",
    body="See attached report",
    body_html="<h1>Report</h1><p>Details in attachment</p>",
    attachments=[Path("report.pdf")],
)

# Send notification
send_notification(
    config=config,
    recipients="ops@example.com",
    subject="Deployment Complete",
    message="Production deployment finished successfully",
)
```

#### Email Troubleshooting

**Connection Failures:**
- Verify SMTP hostname and port are correct
- Check firewall allows outbound connections on SMTP port
- Test connectivity: `telnet smtp.gmail.com 587`

**Authentication Errors:**
- For Gmail: Use App Password, not account password
- Ensure username/password are correct
- Check for 2FA requirements

**Emails Not Arriving:**
- Check recipient's spam folder
- Verify `from_address` is valid and not blacklisted
- Review SMTP server logs for delivery status

## Further Documentation

- [Install Guide](https://github.com/bitranox/soundtouch-watchdog/blob/main/INSTALL.md)
- [Development Handbook](https://github.com/bitranox/soundtouch-watchdog/blob/main/DEVELOPMENT.md)
- [Contributor Guide](https://github.com/bitranox/soundtouch-watchdog/blob/main/CONTRIBUTING.md)
- [Changelog](https://github.com/bitranox/soundtouch-watchdog/blob/main/CHANGELOG.md)
- [Status Socket Protocol](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/protocol.md)
- [Module Reference](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/systemdesign/module_reference.md)
- [License](https://github.com/bitranox/soundtouch-watchdog/blob/main/LICENSE)
