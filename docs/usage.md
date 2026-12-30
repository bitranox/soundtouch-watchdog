# Command line

`soundtouch-watchdog <command> --help` prints the full text for one command, its exit codes
included. This page lists every command, every option and the exit codes.

The commands that read or change the state of a running watchdog (`accept`, `self-check`, `repair`,
`repair-reset`, `release-speaker`, `settings`, `wifi report`) have to run as the user `serve` runs
as, not as root. With the systemd service from [INSTALL.md](../INSTALL.md#running-as-a-service)
that is:

```bash
sudo -u soundtouch-watchdog soundtouch-watchdog self-check
```

## Commands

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

## Global options

They go before the command: `soundtouch-watchdog --profile test check`.

| Option                       | Default | What it does                                                                                    |
|------------------------------|---------|-------------------------------------------------------------------------------------------------|
| `--version`                  |         | print the version and exit                                                                      |
| `--traceback/--no-traceback` | off     | print the full Python traceback on an error                                                     |
| `--profile NAME`             | none    | load the configuration from a named profile                                                     |
| `--set SECTION.KEY=VALUE`    | none    | override one setting for this run; repeatable                                                   |
| `--env-file FILE`            | none    | read this `.env` file instead of searching upward for one; a regular file, not a FIFO or device |
| `-h`, `--help`               |         | print the help                                                                                  |

Settings can also come from environment variables, a `.env` file and configuration files. Which one
wins is in [CONFIG.md](../CONFIG.md#configuration-layers).

## Options of each command

`serve`, `info` and the groups `settings` and `wifi` have no options of their own. `--json` always
means the same: print one JSON envelope instead of text, for scripts.

### `check`

| Option                     | Default | What it does                                                             |
|----------------------------|---------|--------------------------------------------------------------------------|
| `--stations/--no-stations` | off     | also probe the stream of every preset (slow; `serve` does it once a day) |
| `--json`                   | off     | JSON output                                                              |

### `accept`

| Option      | Default | What it does                                           |
|-------------|---------|--------------------------------------------------------|
| `--dry-run` | off     | read and decide, print what would change, save nothing |
| `--json`    | off     | JSON output                                            |

Use `--dry-run` first: the old last-known-good is not kept.

### `test-alert`

| Option            | Default        | What it does                                  |
|-------------------|----------------|-----------------------------------------------|
| `--notifier NAME` | every notifier | send through this one only: `email` or `ntfy` |
| `--heartbeat`     | off            | also ping the heartbeat URL once              |
| `--json`          | off            | JSON output                                   |

### `wifi report`

| Option         | Default                  | What it does                                |
|----------------|--------------------------|---------------------------------------------|
| `--since DATE` | none                     | start here: an ISO date, or a date and time |
| `--days N`     | `report_days` (settings) | cover this many complete days, 1 to 365     |
| `--json`       | off                      | JSON output                                 |

It needs [Wi-Fi sampling](../CONFIG.md#wi-fi-sampling) switched on.

### `mail-preview`

| Option            | Default            | What it does                                                |
|-------------------|--------------------|-------------------------------------------------------------|
| `--out DIR`       | none               | write one HTML page per kind of message into this directory |
| `--send`          | off                | mail the worst case to the configured recipients instead    |
| `--language LANG` | the configured one | `en`, `de`, `es`, `fr`, `it` or `ru`                        |
| `--json`          | off                | JSON output                                                 |

Exactly one of `--out` and `--send` is needed. [What the mails look like](mail-previews.md) shows the pages as
pictures.

### `settings`

| Command                      | What it does                                                              |
|------------------------------|---------------------------------------------------------------------------|
| `settings list`              | list every setting that can be changed, its value and where it comes from |
| `settings set SETTING VALUE` | change one; it wins over the configuration files until it is reset        |
| `settings reset SETTING`     | forget the change, so the configuration files decide again                |

`SETTING` is an id that `settings list` prints. Each of the three takes `--json`. What `VALUE` can
be is in [CONFIG.md](../CONFIG.md#changing-settings-without-a-file).

### `self-check`

| Option         | Default | What it does                                                                  |
|----------------|---------|-------------------------------------------------------------------------------|
| `--speakers N` | 0       | size the reported stop time for this many speakers when the state knows fewer |
| `--streams N`  | 0       | size the reported stop time for this many streams                             |
| `--json`       | off     | JSON output                                                                   |

### `repair`

| Option           | Default  | What it does                                                      |
|------------------|----------|-------------------------------------------------------------------|
| `--speaker NAME` | required | the speaker whose account to repair: its device id or its address |
| `--dry-run`      | off      | judge and plan the repair, write and save nothing                 |
| `--json`         | off      | JSON output                                                       |

### `repair-reset` and `release-speaker`

`repair-reset` takes only `--json`. `release-speaker <device id>` takes the id that `self-check`
lists under "repair held", and `--json`.

### `install-service`

| Option             | Default                       | What it does                                                                      |
|--------------------|-------------------------------|-----------------------------------------------------------------------------------|
| `--user NAME`      | `soundtouch-watchdog`         | the user `serve` runs as; it must exist                                           |
| `--group NAME`     | `soundtouch-watchdog`         | the group `serve` runs as; it must exist                                          |
| `--exec PATH`      | the running one               | the executable the unit starts                                                    |
| `--unit-name NAME` | `soundtouch-watchdog.service` | the unit's file name; the state goes into `/var/lib/<this name without .service>` |
| `--speakers N`     | what the state knows          | how many speakers the site has: sizes the stop timeout                            |
| `--streams N`      | one wave                      | how many streams the presets hold: sizes the stop timeout                         |
| `--print`          | off                           | print the unit and the drop-in, change nothing                                    |
| `--no-start`       | off                           | write and reload, but do not enable or start                                      |
| `--wait SECONDS`   | 0                             | after the start, run `self-check` until it reports nothing new, at most this long |
| `--json`           | off                           | JSON output                                                                       |

### `config`

| Option            | Default | What it does                                      |
|-------------------|---------|---------------------------------------------------|
| `--format FORMAT` | `human` | `human` or `json`                                 |
| `--section NAME`  | all     | show one section only, for example `lib_log_rich` |
| `--profile NAME`  | none    | overrides the global `--profile`                  |

### `config-deploy`

| Option                           | Default                                  | What it does                                                              |
|----------------------------------|------------------------------------------|---------------------------------------------------------------------------|
| `--target LAYER`                 | required                                 | `app`, `host` or `user`; repeatable                                       |
| `--force`                        | off                                      | replace files whose content differs; the old file is kept as `<name>.bak` |
| `--profile NAME`                 | none                                     | overrides the global `--profile`                                          |
| `--permissions/--no-permissions` | as configured (on)                       | set Unix permissions on what it writes                                    |
| `--dir-mode MODE`                | 755 for `app` and `host`, 700 for `user` | directory mode, octal: `750` or `0o750`                                   |
| `--file-mode MODE`               | 644 for `app` and `host`, 600 for `user` | file mode, octal: `640` or `0o640`                                        |

### `config-generate-examples`

| Option              | Default  | What it does                        |
|---------------------|----------|-------------------------------------|
| `--destination DIR` | required | the directory to write the files to |
| `--force`           | off      | overwrite existing files            |

### `send-email` and `send-notification`

Both send one mail through the [`[email]` settings](../CONFIG.md#email-the-email-section). An option
left out takes the configured value.

| Option                                                             | Command                       | What it does                                           |
|--------------------------------------------------------------------|-------------------------------|--------------------------------------------------------|
| `--to ADDRESS`                                                     | both                          | a recipient; repeatable                                |
| `--subject TEXT`                                                   | both, required                | the subject                                            |
| `--body TEXT`                                                      | `send-email`                  | the plain-text body                                    |
| `--body-html HTML`                                                 | `send-email`                  | the HTML body, sent together with the plain text       |
| `--attachment FILE`                                                | `send-email`                  | a file to attach; repeatable                           |
| `--message TEXT`                                                   | `send-notification`, required | the plain-text message                                 |
| `--from ADDRESS`                                                   | both                          | the sender                                             |
| `--smtp-host HOST:PORT`                                            | both                          | the mail server; repeatable                            |
| `--smtp-username NAME`                                             | both                          | the login name                                         |
| `--smtp-password TEXT`                                             | both                          | the password                                           |
| `--use-starttls/--no-use-starttls`                                 | both                          | STARTTLS on or off                                     |
| `--timeout SECONDS`                                                | both                          | the socket timeout                                     |
| `--raise-on-missing-attachments/--no-raise-on-missing-attachments` | `send-email`                  | fail when an attachment is missing, or send without it |
| `--raise-on-invalid-recipient/--no-raise-on-invalid-recipient`     | both                          | fail on an invalid address, or leave it out            |

A password given with `--smtp-password` can be read by every user of the machine in the process
list. Put it into the configuration instead.

## Examples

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
soundtouch-watchdog config-deploy --target app    # -> /etc/xdg/soundtouch-watchdog/config.toml
soundtouch-watchdog config-deploy --target host   # -> /etc/xdg/soundtouch-watchdog/hosts/{hostname}.toml
soundtouch-watchdog config-deploy --target user   # -> ~/.config/soundtouch-watchdog/config.toml

# With profile:
soundtouch-watchdog config-deploy --target app --profile production   # -> /etc/xdg/soundtouch-watchdog/profile/production/config.toml
soundtouch-watchdog config-deploy --target host --profile production  # -> /etc/xdg/soundtouch-watchdog/profile/production/hosts/{hostname}.toml
soundtouch-watchdog config-deploy --target user --profile production  # -> ~/.config/soundtouch-watchdog/profile/production/config.toml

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

# Every command works through the module and through uvx as well
python -m soundtouch_watchdog info
uvx --managed-python --python 3.15 --exclude-newer "7 days" --exclude-newer-package "soundtouch-watchdog=false" --exclude-newer-package "btx-lib-mail=false" --exclude-newer-package "lib-cli-exit-tools=false" --exclude-newer-package "lib-layered-config=false" --exclude-newer-package "lib-log-rich=false" soundtouch-watchdog info
```

### Send mail by hand

#### Simple mail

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

#### HTML mail with attachments

```bash
soundtouch-watchdog send-email \
    --to recipient@example.com \
    --subject "Monthly Report" \
    --body "Please find the monthly report attached." \
    --body-html "<h1>Monthly Report</h1><p>See attached PDF for details.</p>" \
    --attachment report.pdf \
    --attachment data.csv
```

#### Notifications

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

## Exit codes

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
