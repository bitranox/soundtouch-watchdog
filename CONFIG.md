# Configuration System

This project uses [`lib_layered_config`](https://github.com/bitranox/lib_layered_config) to manage configuration through a layered merging system. Configuration values are loaded from multiple sources and merged in a defined order, allowing flexible overrides from system-wide defaults down to individual command-line arguments.

## Key Concepts

- **Layered merging**: Configuration is assembled from multiple files and sources, with later layers overriding earlier ones
- **Linux paths**: Follows the XDG conventions (the watchdog runs on Linux only)
- **Profile support**: Named profiles allow environment-specific configurations (e.g., `production`, `staging`, `test`)
- **TOML format**: All configuration files use TOML syntax
- **Runtime overrides**: Values can be overridden via environment variables or CLI flags without modifying files

---

## Configuration Layers

Configuration is loaded and merged in the following order (lowest to highest precedence):

| Priority | Layer        | Description                                     |
|:--------:|--------------|-------------------------------------------------|
| 1        | **defaults** | Bundled with the package (`defaultconfig.toml`) |
| 2        | **app**      | System-wide settings for all machines           |
| 3        | **host**     | Machine-specific overrides                      |
| 4        | **user**     | User's personal settings                        |
| 5        | **.env**     | First `.env` found upward, else per-user `.env` |
| 6        | **env vars** | Environment variables                           |
| 7        | **CLI**      | Command-line `--set` flags (highest of these)   |

**Merge behavior**: Each layer only needs to specify values it wants to override. Unspecified values inherit from lower layers.

A few `[watchdog]` settings can also be [changed without a file](#changing-settings-without-a-file). Such a
change is no layer: it wins over all of them, `--set` included, until it is reset.

---

## File Locations

### Paths

| Layer    | Path                                    |
|----------|-----------------------------------------|
| defaults | (bundled with package)                  |
| app      | `/etc/xdg/{slug}/config.toml`           |
| host     | `/etc/xdg/{slug}/hosts/{hostname}.toml` |
| user     | `~/.config/{slug}/config.toml`          |
| .env     | `~/.config/{slug}/.env` (fallback)      |

Every layer reads `config.toml` first and then the files in the `config.d/` directory next to it
(for the host layer: `hosts/{hostname}.d/`), in lexical order; a `config.d/` file may be TOML, YAML
or JSON. The app and host layers are read from `/etc/xdg/{slug}/` and then from
`/etc/{slug}/`, and `$XDG_CONFIG_HOME` replaces `~/.config` when it is set. The `.env` row is a
fallback: it is read only when no `.env` is found in the working directory or one of its parents.

### Path Placeholders

| Placeholder  | Value                 |
|--------------|-----------------------|
| `{slug}`     | `soundtouch-watchdog` |
| `{hostname}` | System hostname       |

### Concrete Examples

- User config: `~/.config/soundtouch-watchdog/config.toml`
- App config: `/etc/xdg/soundtouch-watchdog/config.toml`
- Host config: `/etc/xdg/soundtouch-watchdog/hosts/myserver.toml`

---

## CLI Commands

### Global Options

These options apply to all commands and must be specified **before** the command name:

| Option                    | Description                                                               |
|---------------------------|---------------------------------------------------------------------------|
| `--version`               | Show version and exit.                                                    |
| `--profile NAME`          | Load configuration from a named profile (e.g., `production`, `test`).     |
| `--set SECTION.KEY=VALUE` | Override a configuration setting. Can be repeated for multiple overrides. |
| `--env-file PATH`         | Explicit `.env` file path. Skips the default upward directory search.     |
| `--traceback`             | Show full Python traceback on errors (useful for debugging).              |
| `--no-traceback`          | Hide traceback, show only error message (default).                        |

**Example usage:**

```bash
# Use a specific profile
soundtouch-watchdog --profile production config

# Override settings at runtime (repeatable)
soundtouch-watchdog --set lib_log_rich.console_level=DEBUG config
soundtouch-watchdog --set email.from_address=test@example.com --set email.smtp_hosts='["smtp.example.com:587"]' send-email ...

# Load configuration from an explicit .env file
soundtouch-watchdog --env-file /etc/myapp/.env config
soundtouch-watchdog --env-file ./environments/production.env send-notification ...

# Show full traceback for debugging
soundtouch-watchdog --traceback config-deploy --target user
```

---

### View Configuration

Display the merged configuration from all sources (defaults -> app -> host -> user -> .env -> env vars).

#### Options Reference

| Option           | Required | Description                                                   |
|------------------|:--------:|---------------------------------------------------------------|
| `--format`       | No       | Output format: `human` (default) or `json`.                   |
| `--section NAME` | No       | Show only a specific section (e.g., `lib_log_rich`, `email`). |
| `--profile NAME` | No       | Load configuration for a specific profile.                    |

#### Examples

```bash
# Show merged configuration from all sources
soundtouch-watchdog config

# Output as JSON (useful for scripting)
soundtouch-watchdog config --format json

# Show specific section only
soundtouch-watchdog config --section lib_log_rich

# Load configuration for a specific profile
soundtouch-watchdog config --profile production

# Combine options
soundtouch-watchdog config --profile staging --format json --section email
```

### Deploy Configuration Files

Deploy bundled default configuration to platform-specific directories.

Each target gets its `config.toml`, and beside it a `config.d` directory with the companion files
(`40-layered-config.toml`, `50-mail.toml`, `60-watchdog-site.toml` through `69-watchdog-api.toml`,
`90-logging.toml`), every value in them commented out as an example with its default. Set your
values in `config.toml`: a layer's `config.d` files are merged after its `config.toml`, so a value
uncommented there would win over the one in `config.toml`.

An earlier release shipped every `[watchdog]` table in one `60-watchdog.toml`. `config-deploy`
removes that file from each `config.d` it deploys to while it is exactly as an earlier
`config-deploy` wrote it; one that differs (a key uncommented in it, which still applies) is left
in place and named in a warning, for you to move the key to `config.toml` and delete the file.

#### Options Reference

| Option             | Required | Description                                                                                                                   |
|--------------------|:--------:|-------------------------------------------------------------------------------------------------------------------------------|
| `--target`         | Yes      | Target layer: `app`, `host`, or `user`. Can be specified multiple times.                                                      |
| `--force`          | No       | Replace existing files whose content differs; the old file is kept as `<name>.bak`. Without this, existing files are skipped. |
| `--profile NAME`   | No       | Deploy to a profile-specific subdirectory (e.g., `profile/production/`).                                                      |
| `--permissions`    | No       | Set Unix permissions even when the configured `enabled` is false.                                                             |
| `--no-permissions` | No       | Disable permission setting; use system umask instead. Not combinable with a mode option.                                      |
| `--dir-mode MODE`  | No       | Override directory permissions (octal: `750` or `0o750`).                                                                     |
| `--file-mode MODE` | No       | Override file permissions (octal: `640` or `0o640`).                                                                          |

#### Basic Examples

```bash
# Create user configuration file
soundtouch-watchdog config-deploy --target user

# Deploy to system-wide location (requires privileges)
sudo soundtouch-watchdog config-deploy --target app

# Deploy host-specific configuration
sudo soundtouch-watchdog config-deploy --target host

# Deploy to multiple locations at once
soundtouch-watchdog config-deploy --target user --target host

# Overwrite existing configuration
soundtouch-watchdog config-deploy --target user --force

# Deploy to a specific profile directory
soundtouch-watchdog config-deploy --target user --profile production

# Deploy production profile and overwrite if exists
soundtouch-watchdog config-deploy --target user --profile production --force
```

Every target receives `config.toml` plus `config.d/40-layered-config.toml`, `config.d/50-mail.toml`,
`config.d/60-watchdog-site.toml` through `config.d/69-watchdog-api.toml` (see "Where each setting
lives") and `config.d/90-logging.toml` (the host target writes `hosts/{hostname}.toml` and `hosts/{hostname}.d/`). With `--force`, a file whose content differs from the bundled one is
replaced and the old file is kept as `<name>.bak` (numbered, `<name>.bak.1` and so on, when a
backup already exists); a file whose content is already identical is left as it is, mode
included. When nothing differs, `config-deploy --force` writes nothing and says so.

#### Deploying for Other Users

To deploy user-level configuration for a different user account, use `sudo -u`:

```bash
# Deploy user config for 'serviceaccount' user
sudo -u serviceaccount soundtouch-watchdog config-deploy --target user

# Deploy with a specific profile
sudo -u serviceaccount soundtouch-watchdog config-deploy --target user --profile production

# The config will be created at that user's home directory:
# /home/serviceaccount/.config/soundtouch-watchdog/config.toml
```

**Important notes:**

- Using `sudo` alone (without `-u`) deploys to root's home directory, not the target user's
- Always use `sudo -u <username>` when deploying for service accounts or other users
- Files are created with ownership of the target user (correct behavior)
- File permissions are set according to the `user` layer's configured modes (built in: `0o700`/`0o600` = private)

**Common deployment scenarios:**

```bash
# System admin deploying app-wide config (all users)
sudo soundtouch-watchdog config-deploy --target app

# System admin deploying for a service account
sudo -u myservice soundtouch-watchdog config-deploy --target user

# System admin deploying host-specific config
sudo soundtouch-watchdog config-deploy --target host

# Regular user deploying their own config (no sudo needed)
soundtouch-watchdog config-deploy --target user
```

#### File Permissions

`config-deploy` sets Unix file permissions based on the target layer.

| Target | Directory Mode      | File Mode           | Description                             |
|--------|:-------------------:|:-------------------:|-----------------------------------------|
| `app`  | `0o755` (rwxr-xr-x) | `0o644` (rw-r--r--) | World-readable for system-wide config   |
| `host` | `0o755` (rwxr-xr-x) | `0o644` (rw-r--r--) | World-readable for host-specific config |
| `user` | `0o700` (rwx------) | `0o600` (rw-------) | Private to user only                    |

**Permission options:**

```bash
# Skip permission setting entirely (use system umask)
soundtouch-watchdog config-deploy --target user --no-permissions

# Override directory mode (octal)
soundtouch-watchdog config-deploy --target user --dir-mode 750

# Override file mode (octal)
soundtouch-watchdog config-deploy --target user --file-mode 640

# Both overrides together
soundtouch-watchdog config-deploy --target user --dir-mode 750 --file-mode 640

# Octal formats: both "750" and "0o750" are accepted
soundtouch-watchdog config-deploy --target user --dir-mode 0o750
```

A mode must be a plain octal literal (`750` or `0o750`; no sign, whitespace, `_` or other base)
within `0`..`0o7777`. Because the deployed files can hold credentials, a mode is also refused when
it sets the setuid, setgid or sticky bit, grants group or world write, puts an execute bit on a
file, or takes the owner's access away (a directory needs owner `rwx`, a file owner `rw`). Group
write is refused like world write because a group can hold every local account, and a
configuration file never needs `x`. A refused mode is a usage error
(exit 2) that names the offending bits, and nothing is written.

**Configurable defaults:**

Permission defaults can be customized in `[lib_layered_config.default_permissions]`:

```toml
[lib_layered_config.default_permissions]
# Values: octal strings ("0o755", "755"); a bare integer is refused (see below)
app_directory = "0o755"
app_file = "0o644"
host_directory = "0o755"
host_file = "0o644"
user_directory = "0o700"
user_file = "0o600"

# Set to false to disable permission setting by default
enabled = true
```

`config-deploy` decides none of this itself: it passes its options and any `--set` of this
section to lib_layered_config, which applies each target's own layer modes. The library reads the
section from the bundled defaults, the configuration files this deploy does not target (with or
without `--force`) and the environment, with the `--set` values laid over them. A user file decides
only the `user_*` keys and `enabled`: its `app_*`/`host_*` keys are dropped with a
`deploy_setting_ignored` warning, valid or not, so a user cannot widen what a system-wide deploy
writes. It never reads `.env` for it (neither one found from the working directory nor an explicit
`--env-file`), so a `.env` can neither change a deployed mode nor block a deploy.
`--dir-mode`/`--file-mode` override the configured modes for every target, and a key left out falls
back to the layer default in the table above. Without `--permissions`/`--no-permissions`, `enabled`
decides; `enabled = false` behaves like `--no-permissions`, and `--permissions` sets the modes
anyway.

A configured mode follows the same rules as `--dir-mode`/`--file-mode`: a plain octal STRING
(`"0o750"`, `"750"`) in 0..0o7777, never setuid/setgid/sticky, group or world write, an execute bit
on a file, or a directory without owner `rwx` / a file without owner `rw`. A bare integer is refused
rather than reinterpreted: TOML `user_file = 400`, `--set ...user_file=400` and an environment value
`400` all arrive as the DECIMAL integer 400, which is `0o620`, not the owner-read-only mode the
digits suggest. Quote it in TOML (`user_file = "640"`); in an environment variable or `--set`, use
the `0o` prefix (`0o640`), which is never read as a number. `enabled` must be a real boolean
(`true`/`false` in TOML, an environment variable or `--set`); `"no"`, `"off"`, `0` or `1` are
refused rather than read as one. An unknown key in the section is refused rather than ignored.
Any violation in a setting the deploy reads stops `config-deploy` before it writes anything, with
exit 78, one line per problem naming the key and where it was set, and a hint, for example:

```text
Error: lib_layered_config.default_permissions.user_file: a bare integer is read as decimal (400 = 0o620); write the mode as an octal string: "0o640" (quoted) in a file, 0o640 in the environment or a runtime override (such as an application's --set) (source: env)
Hint: to deploy anyway, pass both --dir-mode and --file-mode (the built-in modes are 700 and 600 for user, 755 and 644 for app and host); --no-permissions also deploys, but leaves every mode to the umask, which can make a user file that holds secrets readable by other accounts.
```

The same refusal applies when a file the library reads cannot be loaded: `config-deploy` never
falls back to the layer defaults, which may be wider than what was configured. A refused `--set`
of the section names `(source: override)` and has no hint, since no option gets past it: fix or
drop the `--set`. The files a deploy writes are never read for it, so `config-deploy --force`
replaces a destination that carries a bad value, or does not parse at all, without further options.

### Generate Example Configuration Files

Create small generic example files that show where the file of each configuration layer goes. They
hold a made-up `[service]` table and none of this tool's settings: for every setting with its
default and an explanation, use `config-deploy`.

#### Options Reference

| Option              | Required | Description                                                         |
|---------------------|:--------:|---------------------------------------------------------------------|
| `--destination DIR` | Yes      | Directory to write example files.                                   |
| `--force`           | No       | Overwrite existing files. Without this, existing files are skipped. |

#### Examples

```bash
# Generate examples in a specific directory
soundtouch-watchdog config-generate-examples --destination ./examples

# Overwrite existing example files
soundtouch-watchdog config-generate-examples --destination ./examples --force

# Generate examples in current directory
soundtouch-watchdog config-generate-examples --destination .
```

#### Generated Files

On Linux, below the destination:

| File                                                 | Description                            |
|------------------------------------------------------|----------------------------------------|
| `xdg/soundtouch-watchdog/config.toml`                | The app layer's file                   |
| `xdg/soundtouch-watchdog/hosts/your-hostname.toml`   | A host layer's file                    |
| `home/soundtouch-watchdog/config.toml`               | The user layer's file                  |
| `home/soundtouch-watchdog/config.d/10-override.toml` | A split file of the user layer         |
| `.env.example`                                       | A `.env` file; its keys take no prefix |

### Runtime Overrides

Use `--set` to override configuration values without modifying files. This option:
- Has the **highest precedence** among the configuration layers; for logging, lib_log_rich's own `LOG_*` variables still override it
- Does not override a [setting changed without a file](#changing-settings-without-a-file)
- Can be **repeated** to set multiple values
- Must appear **before** the command name

#### Syntax

```
--set SECTION.KEY=VALUE
--set SECTION.SUBSECTION.KEY=VALUE
```

#### Examples

```bash
# Override a single value
soundtouch-watchdog --set lib_log_rich.console_level=DEBUG config

# Override multiple values
soundtouch-watchdog --set lib_log_rich.console_level=DEBUG --set lib_log_rich.console_format_preset=short config

# Override nested values
soundtouch-watchdog --set email.attachments.max_size_bytes=10485760 config

# Override with JSON arrays/objects (use single quotes around the value)
soundtouch-watchdog --set email.smtp_hosts='["smtp.example.com:587"]' config
soundtouch-watchdog --set email.recipients='["admin@example.com", "ops@example.com"]' config

# Combine with profile
soundtouch-watchdog --profile production --set lib_log_rich.console_level=DEBUG config
```

#### Supported Value Types

| Type        | Example                                                       |
|-------------|---------------------------------------------------------------|
| String      | `--set section.key=value`                                     |
| Integer     | `--set section.timeout=30`                                    |
| Float       | `--set section.ratio=0.5`                                     |
| Boolean     | `--set section.enabled=true` or `--set section.enabled=false` |
| JSON Array  | `--set section.hosts='["a.com", "b.com"]'`                    |
| JSON Object | `--set section.metadata='{"key": "value"}'`                   |

---

## Profiles

Profiles provide isolated configuration namespaces for different environments (e.g., `production`, `staging`, `test`).

### Profile Name Requirements

Profile names are validated for security and cross-platform compatibility:

| Rule                   | Description                                                                               |
|------------------------|-------------------------------------------------------------------------------------------|
| **Maximum length**     | 64 characters                                                                             |
| **Allowed characters** | ASCII letters (`a-z`, `A-Z`), digits (`0-9`), hyphens (`-`), underscores (`_`)            |
| **Start character**    | Must start with a letter or digit (not `-` or `_`)                                        |
| **Reserved names**     | Windows reserved names rejected: `CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9` |
| **Path safety**        | No path separators (`/`, `\`) or traversal sequences (`..`)                               |

**Valid examples:** `production`, `staging-v2`, `test_env`, `dev01`

**Invalid examples:** `../etc` (path traversal), `-invalid` (starts with hyphen), `CON` (Windows reserved)

### Which Layers Are Affected?

| Layer    | Affected by Profile? | Notes                                                                        |
|----------|:--------------------:|------------------------------------------------------------------------------|
| defaults | No                   | Always loaded from package                                                   |
| app      | Yes                  | Uses `profile/<name>/` subdirectory                                          |
| host     | Yes                  | Uses `profile/<name>/` subdirectory                                          |
| user     | Yes                  | Uses `profile/<name>/` subdirectory                                          |
| .env     | Fallback only        | The per-user fallback `.env` uses `profile/<name>/`; one found upward is not |
| env vars | No                   | Environment                                                                  |
| CLI      | No                   | Command line                                                                 |

### Profile Path Examples

**Without profile:**
- `~/.config/soundtouch-watchdog/config.toml`

**With profile `production`:**
- `~/.config/soundtouch-watchdog/profile/production/config.toml`

### Reading Behavior

Profile directories are **separate namespaces**. Configuration deployed with a profile is only visible when reading with that same profile.

| Command                       | Sees `app` layer?                  | Sees `user` layer?                 |
|-------------------------------|------------------------------------|------------------------------------|
| `config` (no profile)         | Only if deployed without profile   | Only if deployed without profile   |
| `config --profile production` | Only if deployed with `production` | Only if deployed with `production` |

**Example**: If you deploy `app` with `--profile production` but `user` without a profile:

| Command                       | app layer | user layer |
|-------------------------------|:---------:|:----------:|
| `config`                      | No        | Yes        |
| `config --profile production` | Yes       | No         |

---

## Environment Variables

Configuration can be overridden via environment variables using two methods:

### Method 1: Native lib_log_rich Variables

For logging configuration, use the native `LOG_*` variables (highest precedence):

```bash
LOG_CONSOLE_LEVEL=DEBUG soundtouch-watchdog check
LOG_ENABLE_GRAYLOG=true LOG_GRAYLOG_ENDPOINT="logs.example.com:12201" soundtouch-watchdog check
```

### Method 2: Application-Prefixed Variables

For any configuration section, use the format: `<PREFIX>___<SECTION>__<KEY>=value`

```bash
SOUNDTOUCH_WATCHDOG___LIB_LOG_RICH__CONSOLE_LEVEL=DEBUG soundtouch-watchdog check
SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_HOSTS='["smtp.example.com:587"]' soundtouch-watchdog config --section email
```

**Separator reference:**
- `___` (triple underscore) - separates prefix from section
- `__` (double underscore) - separates section from key

---

## .env File Support

Create a `.env` file in your project directory for local development overrides:

```bash
# .env
LOG_CONSOLE_LEVEL=DEBUG
LOG_CONSOLE_FORMAT_PRESET=short
LOG_ENABLE_GRAYLOG=false
```

By default, the application searches upward from the current directory to discover `.env` files.

Logging takes only the `LOG_*` lines of a `.env` into the process environment, with no
`${VAR}` expansion and never over a variable that is already set; every other line is read as
configuration only. With `--env-file`, that file is the one both read, so a refused `LOG_*` value
in it stops every command with exit 78, as one set in the environment does. Without it, the two
searches can pick different files: logging's stops at the project root (a directory holding
`pyproject.toml` or `.git`), passes over a directory it cannot enter, and never reads the
per-user fallback (`$XDG_CONFIG_HOME/soundtouch-watchdog/.env`) that the configuration loader
also tries. For logging settings that must apply
wherever the command runs, use `--env-file`, the environment, or the `[lib_log_rich]` section.

An unquoted `.env` value is converted the same way an environment variable is: `true`/`false`
become a boolean, a number becomes a number only when it converts back to the same text (`007`
and `1.50` stay text), a JSON list or object becomes one, and
`null`/`none` become empty - except for a secret key (a password, a token, a `secret_*` key),
where an unquoted `null`/`none` stays the text written. A text field that is not meant to be any
of those (`watchdog.admin.username`, `watchdog.admin.password`, `watchdog.ntfy.token`,
`watchdog.ntfy.topic`, `watchdog.alerts.site`, `email.smtp_username`, `email.smtp_password`) reads
an unquoted all-digit `.env` or environment value back as the digits it was written as. Every
other conversion of one of those fields is refused with exit 78 by the commands that read its
section, naming the key: an unquoted `true`/`false`, list, object or `null`/`none`, a number that
is not a plain integer (`3.5`, `1e3`, also inside a JSON object; a JSON integer is read as its
digits, so a member written `-0` reads as `0`), and any number from a TOML file
or `--set` (`password = 1e3`, `--set watchdog.admin.password=1.50`), because the text written
(`1e3`, `0x1F`, `1_000`, `1.50`) cannot be recovered from the number. Write the value quoted
(`EMAIL__SMTP_PASSWORD="12345678"`, `password = "1e3"`, and on a command line
`--set 'watchdog.admin.password="1.50"'` - the outer single quotes keep the shell from removing
the inner ones) to keep it text in every case; an environment variable cannot be quoted that way,
so set such a value in `.env` or a TOML file instead:

```bash
# An all-digit password is read as the digits written; quoting it works too and is clearer.
EMAIL__SMTP_PASSWORD=12345678
EMAIL__SMTP_PASSWORD="12345678"
```

To load a specific `.env` file instead, use `--env-file`:

```bash
# Load from an explicit path (skips upward directory search)
soundtouch-watchdog --env-file /opt/myapp/config/.env config
soundtouch-watchdog --env-file ./environments/staging.env send-notification ...
```

The file must exist and be readable; Click validates this before the command runs.

---

## Default Configuration

The `defaultconfig.toml` and files in `defaultconfig.d/` (bundled with the package) provide baseline values. These serve as the fallback when no external configuration files are deployed.

## Where each setting lives

| Shipped file                       | Tables                                                                                                                             |
|------------------------------------|------------------------------------------------------------------------------------------------------------------------------------|
| `60-watchdog-site.toml`            | `[watchdog]`, `[watchdog.admin]`, `[watchdog.state]`                                                                               |
| `61-watchdog-intervals.toml`       | `[watchdog.intervals]`                                                                                                             |
| `62-watchdog-timeouts.toml`        | `[watchdog.timeouts]`                                                                                                              |
| `63-watchdog-alerting.toml`        | `[watchdog.thresholds]`, `[watchdog.alerts]`                                                                                       |
| `64-watchdog-messages.toml`        | `[watchdog.messages]` (`language`, `start_outage_s`, `updates`), `[watchdog.messages.email]`, `[watchdog.messages.ntfy]`           |
| `65-watchdog-notifiers.toml`       | `[watchdog.ntfy]`, `[watchdog.heartbeat]`                                                                                          |
| `66-watchdog-repair.toml`          | `[watchdog.repair]`, `[watchdog.repair.clock]`, `[watchdog.repair.account]`, `[watchdog.repair.short]`, `[watchdog.repair.wedged]` |
| `67-watchdog-service-manager.toml` | `[watchdog.service_manager]`                                                                                                       |
| `68-watchdog-reachability.toml`    | `[watchdog.ssh]`, `[watchdog.wifi]`                                                                                                |
| `69-watchdog-api.toml`             | `[watchdog.api]`                                                                                                                   |

The file names group the settings; the table names are what a configuration, an environment
variable or `--set` addresses, so a value set in `config.toml` works whichever file ships it.

---

## Logging: HTTP client noise, masked secrets and the traceback extra cap

### httpx/httpx2 and httpcore/httpcore2 stay at WARNING

`[lib_log_rich]` settings (`console_level`, `backend_level`, `graylog_level`) are each one floor
applied to everything; there is no per-named-logger level in `lib_log_rich.RuntimeConfig` to set
only `httpx2` or `httpcore2` lower or higher than the rest. So this project sets a floor on those
four stdlib logger names itself, in `adapters/logging/setup.py`, right after it wires stdlib
logging into `lib_log_rich`: `httpx`, `httpx2`, `httpcore`, `httpcore2` never log below `WARNING`,
whatever `console_level`/`backend_level` are set to (including `DEBUG`). This matters because:

- `httpx`/`httpx2` log every request at `INFO` with its **full URL**, which can carry a secret
  token in the query string or path (the ntfy publish URL, the heartbeat's secret ping URL).
- `httpcore`/`httpcore2` log the response at `DEBUG`, **response headers included**.

Setting `--set lib_log_rich.console_level=DEBUG` (see "Environment Variables" above) to debug a
stuck pass does not lower this floor: it is a separate, fixed floor on those four loggers only,
and no setting moves it.

### A configured secret is masked as `***`

`***` in a log message or field stands where a secret stood. The values of `[email] smtp_password`,
`[watchdog.admin] password`, `[watchdog.heartbeat] secret_url` and `[watchdog.ntfy] token` are
replaced wherever their exact text occurs, percent-encoded or escaped as JSON or Python's `repr`
writes it too, and also where line breaks, tabs or invisible characters split it. So a secret that
is an ordinary word blanks that word everywhere: with the token `kitchen`, every `kitchen` in the
log reads `***`. In a sentence the watchdog always writes the same way, that gap gives the word away to
anyone who can read the log, so use a long random value for each of the four. No setting switches
the masking off. `[lib_log_rich] scrub_patterns` works beside it, by field name.

The `Error:` line `serve` prints on stderr when it ends by itself (the start message reached no
notifier, the state file or its lock was refused) is masked the same way: under systemd it goes to
the journal.

Control characters (terminal colour codes, text direction overrides, every zero-width character) are
taken out of every log message and field, and a run of line breaks or tabs becomes one space, so
text from a speaker or a server cannot forge or colour a log line. That includes the zero-width
joiners, so a joined emoji shows as its parts and Persian text loses its non-joiners. A field whose
name ends in `_traceback` keeps its line breaks.

A field that holds more than 10000 values, or a list that contains itself, is logged as `***`.

Not masked:

- a secret under 4 characters, or one written in base64 or cut short;
- the name of a log field;
- one the configuration does not hold: `send-email --smtp-password`, or a secret only the profile
  of `config --profile <name>` sets, which is loaded after logging started;
- a field that is neither text nor a list or table of text, a traceback logged as `exc_info`, and
  a field bound to the log context.

### The failing-pass traceback is capped by `extra_max_value_chars`

A pass that fails sends its traceback as the `pass_traceback` extra on the ERROR log line (every
URL in it cut to its host first), not as `exc_info`, which `lib_log_rich` would render on every sink
without scrubbing it. The send commands do the same: an unexpected error in `send-email` or
`send-notification` logs `send_traceback`, and a failed SMTP delivery logs `smtp_traceback` at
DEBUG. `lib_log_rich`'s `[lib_log_rich.payload_limits] extra_max_value_chars` (default `512`, see
`defaultconfig.d/90-logging.toml`) caps **every** extra value after it is stringified, these
tracebacks included. A traceback longer than that is truncated in the journal/console/Graylog
line. To see a longer traceback, raise the cap:

```bash
soundtouch-watchdog --set lib_log_rich.payload_limits.extra_max_value_chars=4096 serve
# or
SOUNDTOUCH_WATCHDOG___LIB_LOG_RICH__PAYLOAD_LIMITS__EXTRA_MAX_VALUE_CHARS=4096 soundtouch-watchdog serve
```

---

## Email: the `[email]` section

The email notifier and `send-email` read their SMTP settings from `[email]` and
`[email.attachments]`. Each table below names the file key, the field it fills, its type and
its default.

### Fields

`EmailConfig` (`adapters/email/config.py`, re-exported by `adapters/email/sender.py`) subclasses
btx_lib_mail's `ConfMail`: frozen, a name that is not a field is refused, the password is a
`SecretStr`, and a validation error never shows the password or a host. It adds `from_address` and
`recipients`. ConfMail checks every SMTP host's syntax (port range, IPv6 brackets, host name
labels) when it loads, so `EmailConfig` has no host check of its own. In Python the fields use
the library's names; the configuration file keeps its own keys (fourth column).

| Field                          | Type                | Default | File key (`[email]`)           | Description                                                      |
|--------------------------------|---------------------|---------|--------------------------------|------------------------------------------------------------------|
| `smtphosts`                    | `list[str]`         | `[]`    | `smtp_hosts`                   | SMTP servers in `host[:port]` format                             |
| `from_address`                 | `str \| None`       | `None`  | `from_address`                 | Default sender address                                           |
| `recipients`                   | `list[str]`         | `[]`    | `recipients`                   | Default recipient addresses                                      |
| `smtp_username`                | `str \| None`       | `None`  | `smtp_username`                | SMTP authentication username; text only: a number is refused     |
| `smtp_password`                | `SecretStr \| None` | `None`  | `smtp_password`                | SMTP authentication password; unwrap with `.get_secret_value()`  |
| `smtp_use_starttls`            | `bool`              | `True`  | `use_starttls`                 | Enable STARTTLS negotiation                                      |
| `smtp_starttls_verify`         | `bool`              | `True`  | `starttls_verify`              | Verify the server certificate after STARTTLS                     |
| `smtp_timeout`                 | `float`             | `30.0`  | `timeout`                      | Socket timeout in seconds                                        |
| `smtp_local_hostname`          | `str \| None`       | `None`  | `local_hostname`               | Host name announced in EHLO; `None` looks it up once per process |
| `smtp_delivery_deadline`       | `float \| None`     | `None`  | `delivery_deadline`            | Upper bound in seconds for one SMTP session; `None` for none     |
| `recipient_max_count`          | `int \| None`       | `1000`  | `recipient_max_count`          | Most recipients one send accepts; `None` lifts the limit         |
| `raise_on_missing_attachments` | `bool`              | `True`  | `raise_on_missing_attachments` | Raise on missing attachment files                                |
| `raise_on_invalid_recipient`   | `bool`              | `True`  | `raise_on_invalid_recipient`   | Raise on invalid recipient addresses                             |

### Attachment security fields

| Field                                    | Type                      | Default      | File key (`[email.attachments]`) | Description                                             |
|------------------------------------------|---------------------------|--------------|----------------------------------|---------------------------------------------------------|
| `attachment_allowed_extensions`          | `frozenset[str] \| None`  | `None`       | `allowed_extensions`             | Whitelist of allowed extensions                         |
| `attachment_blocked_extensions`          | `frozenset[str]`          | POSIX + Win  | `blocked_extensions`             | Blacklist of blocked extensions (both lists, every OS)  |
| `attachment_allowed_directories`         | `frozenset[Path] \| None` | `None`       | `allowed_directories`            | Whitelist of allowed source directories                 |
| `attachment_blocked_directories`         | `frozenset[Path]`         | OS defaults  | `blocked_directories`            | Blacklist of blocked directories                        |
| `attachment_max_size_bytes`              | `int \| None`             | `26_214_400` | `max_size_bytes`                 | Maximum file size (25 MiB), `None` to disable           |
| `attachment_max_count`                   | `int \| None`             | `100`        | `max_count`                      | Most attachments one send accepts, `None` to disable    |
| `attachment_allow_symlinks`              | `bool`                    | `False`      | `allow_symlinks`                 | Whether symlinks are permitted                          |
| `attachment_raise_on_security_violation` | `bool`                    | `True`       | `raise_on_security_violation`    | Raise or skip on security violation                     |
| `attachment_allow_empty_blocklists`      | `bool`                    | `False`      | not exposed                      | Allow an empty blocked set (blocks nothing) from Python |

### How the section is read

lib_layered_config is the only reader of configuration: it merges every layer (the shipped
defaults, the app, host and user files, `.env`, the environment, `--set`) into one mapping.
`load_email_config_from_dict()` turns that mapping's `[email]` section into an `EmailConfig`:

- the six keys in the fourth column that differ from the field names are mapped;
- `[email.attachments]` keys become `attachment_<key>`;
- a key that is not listed is refused (exit 78, `email.<key>: unknown key`), whatever layer it came from;
- blank text means "not configured"; a single host or address string is a one-entry list;
- an empty attachment list (`[]` or a blank string) means the library's defaults, and any other
  value that is not a list, such as a comma-separated string, is refused, as is a blank entry;
- a limit of 0 (`max_size_bytes`, `max_count`, `recipient_max_count`, `delivery_deadline`) means no limit.

With several `recipients`, `serve` counts a message as delivered once the mail server took it for at
least one of them, so the others' refusal does not send it again to those who have it. A recipient
that was refused gets that alert with its next reminder (`cooldown_s`) at the earliest. The log then
has a warning, `delivery: email reached 1 of 2 recipients and counts as delivered`, that names the
missing one by its place in the list, never by its address. No `notifier-failing` alert is raised for
it. `test-alert` reports such a send as failed and exits 1, so run it after changing the list.

A refused section is reported as one `Error:` line naming every problem as
`email.<file key>: <reason>`, joined by `; ` (`describe_rejection` in `adapters/cli/config_load.py`),
never with the refused value.

`adapters/email/config.py` also exports the key tables the loader works from:

| Name                | Content                                                                      |
|---------------------|------------------------------------------------------------------------------|
| `SECTION_KEYS`      | Every key `[email]` accepts (the `attachments` table included)               |
| `ATTACHMENT_KEYS`   | Every key `[email.attachments]` accepts; each names field `attachment_<key>` |
| `FILE_KEY_TO_FIELD` | File key -> `EmailConfig` field, for the six keys whose names differ         |

### Setting up mail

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

### Gmail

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

Try it with `soundtouch-watchdog test-alert --notifier email`.

### When no mail arrives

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

## Alerting through a proxy: ntfy and the heartbeat ignore it

Neither the ntfy notifier nor the dead-man heartbeat GET honours `HTTPS_PROXY`/`HTTP_PROXY` (or
their lowercase forms): both avoid every `httpx2.Client` convenience that would quote a secret
(the full URL, including the ntfy token or the heartbeat's secret ping URL) in a log line or an
exception message, and that is also what reads those environment variables.

- The ntfy notifier builds its `httpx2.Client` with an explicit `transport=`, which makes
  `httpx2` set `allow_env_proxies=False` for that client.
- The heartbeat calls its transport directly (`transport.handle_request(...)`), bypassing
  `httpx2.Client` entirely, so there is no client there to read the proxy variables at all.

A host that reaches the internet only through a proxy therefore **cannot** alert through ntfy or
ping the heartbeat URL. Email follows the SMTP host(s) configured under `[email] smtp_hosts`
instead: `btx_lib_mail`/`smtplib` connect to them directly over TCP and have no
`HTTPS_PROXY`/`HTTP_PROXY` support to begin with, so email keeps working on a site that still has
direct SMTP egress even while ntfy and the heartbeat go dark.

---

## Messages: which notifier is sent what

Each configured notifier has its own table, `[watchdog.messages.email]` and
`[watchdog.messages.ntfy]`, with one level for each message:

- `"always"`: sent whenever it is due.
- `"on_error"`: sent only when it tells of something wrong. This is the default for every message
  except `wifi_report` for ntfy, which is `"never"`: its text is far longer than a push message.
- `"never"`: not sent to this notifier.

`true` and `false` still work and mean `"always"` and `"never"`, and so do `1` and `0`, `on` and `off`,
`yes` and `no`, as an environment variable or a `.env` line may spell them. A message kept from one notifier
still goes to the other. A table for a notifier that is not configured has no effect. The shipped
file is `64-watchdog-messages.toml`. A level or a muted kind that was
[changed without a file](#changing-settings-without-a-file) wins over these tables until it is reset;
`settings list` shows which.

| Key | Type | The message | At `"on_error"` |
|---|---|---|---|
| `start` | level | The start message: how long the watchdog was not running | only after an outage, or when stored data was damaged or could not be read (below) |
| `corrupt_state` | level | The notice that a corrupt state file was moved aside (where the start message is sent, its gap line says so too), the notice that `serve`'s start moved a damaged Wi-Fi sample database aside, and the notice that a damaged `settings.json`, the settings changed without a file, was moved aside | as `"always"` |
| `alerts` | level | Faults that passed their threshold and confirm hold | as `"always"` |
| `recoveries` | level | An alerted fault has cleared | as `"always"` |
| `first_pass_summary` | level | What is held so far, until every speaker has a last-known-good | as `"never"`: it never tells of an error |
| `failing_passes` | level | Several passes in a row failed (the watchdog itself is in trouble) | as `"always"` |
| `passes_complete_again` | level | Passes complete again after that report | as `"always"` |
| `repairs` | level | Every result of the clock, preset and POWER repairs, dry runs included (see "Repair: the speaker clock") | every result but a repair that worked: the fault's own alert is not sent then either, only the log has it. A dry run repaired nothing, so its report is sent |
| `wifi_report` | level | The daily Wi-Fi report, or why it could not be made, while `[watchdog.wifi] enabled` is on (see "Wi-Fi sampling") | only when a speaker's badge is not `OK` for the day it is about, or for an earlier day of the report no notifier was told of (it refused that report, or the report could not be made), or when the report could not be made |
| `muted_kinds` | list | Alert kinds this notifier never sends, nor their recoveries (`"unreachable"`) |  |

`[watchdog.messages] language` is the language every message is written in, by email and by ntfy alike:
`"en"` (English, the default), `"de"` (German), `"es"` (Spanish), `"fr"` (French), `"it"` (Italian) or `"ru"`
(Russian). Any other word is a configuration error (exit code 78).

- The names of speakers, stations and settings, the commands to run, a fault's own word (`unreachable`) and the
  errors of other programs stay as they are. So do the log, the status socket and the command line, which
  are English.
- A text or a label without a translation is sent in English: a message is never held back for it. The log says
  how many there were. It can miss one: a name can hold anything, so an untranslated sentence in front of a known
  one ("... button 3") is taken for a long name.
- A new language changes only how the next message is written. A fault that was already alerted is not alerted again.
- `mail-preview --out DIR --language de` writes every kind of mail in that language to look at first.
- `test-alert`, and `mail-preview` without `--language`, use the language that is set, also when it was changed
  while `serve` runs (see "Changing settings without a file"). A user who cannot read those changes gets
  the configured language and a line on stderr that says so.
- This page quotes the words of the English mails, such as a badge (`NO LOGIN`), a heading ("What happened") or
  `Fix:`. In another language the mail has the translated word at the same place.
- A script of your own that mails something, an updater for example, is not translated.

With `start` at `"on_error"`, the start message is sent when no pass completed for more than
`[watchdog.messages] start_outage_s` seconds (`3600`, `60..604800`), when the state could not be read,
or when the state file, the Wi-Fi sample database or the file of the changed settings ("Changing
settings without a file") was damaged. A shorter stop, an update for
example, and the very first start send nothing. A gap that `self-check` does not call stale yet
(`stale_after_site_intervals` times `site_pass_s`) never counts as an outage. The gap is read off the
host's clock. A clock behind the last completed pass counts as an outage, since the gap is then not
known. A clock that comes back after a power cut at about the time the power went (a host without a
battery-backed clock, before its time is synchronised) makes the gap look short, and no start message
is sent. `serve` logs the gap it saw when no notifier is sent the start message because nothing was wrong.

`[watchdog.messages] updates` (a level, `"on_error"` by default) is for a script of your own that updates
the watchdog and mails the result; the watchdog sends no such message itself. The script reads the
level with `soundtouch-watchdog settings list --json`, run as the user `serve` runs as: the `value` of the
entry `messages.updates`, always one of the three words, a level changed without a file included ("Changing
settings without a file"). `"on_error"` stands for an update that failed or was rolled back. `config` shows
only what the files and the environment say.

How serve routes by these levels ("on" below means a level other than `"never"`):

- A recovery goes only where its alert goes: a notifier that does not carry a fault's alert is
  not sent its recovery either. A level changed between an alert and its recovery moves the
  recovery with it (as the levels are now).
- "Passes complete again" goes only where the failing-passes report goes.
- A clock repair report stays owed until a notifier it goes to took it, so it can be
  sent twice but is never lost; while it is owed, that speaker's clock is not repaired again. With
  `repairs` off everywhere, a report is settled at once and logged as a warning. One that no
  notifier gets because the repair worked is settled at once too, and logged as information.
- A part no notifier carries is settled at once, so it is not held back or sent later. The pass's
  log line counts the recoveries settled that way; a corrupt notice no notifier carries (the state
  file's, the Wi-Fi sample database's or that of the changed settings) is logged as a
  warning naming where the corrupt file was moved. An alert kind that no notifier carries is still found
  and logged, but never held, alerted or recovered.
- The daily Wi-Fi report stays owed until a notifier it goes to took it. With
  `wifi_report` off everywhere it is neither built nor owed. A day with nothing wrong that every
  notifier leaves out is settled without a message, and logged. A day with something wrong is not
  dropped because its report reached nobody: the next report is sent even if its own day was fine, as
  long as it still covers the day nobody was told of (`report_days`; with `report_days = 1` it never
  does). A notifier that refuses it is sent
  whatever else was due without it, in the same pass ("The daily Wi-Fi report").
- The start message goes to each notifier whose `start` has it sent, and the corrupt-state notice to each
  whose `corrupt_state` is on, alone when `start` is off. While Wi-Fi sampling is on, `serve`'s
  start checks the sample database (`watchdog.sqlite` in the state directory) first and moves a
  damaged one aside with its `-wal` and `-shm` (`watchdog.sqlite.corrupt-<epoch seconds>`); its
  notice goes where `corrupt_state` is on, beside the state file's, and every pass's message carries
  it until such a notifier took it. The notice of a damaged `settings.json` goes the same way, found at the
  start or before any pass. With `corrupt_state` off but `start` on, the start message is sent and says in
  its gap line that the state file was corrupt; a damaged database or `settings.json` it does not name.
  serve exits 75 when no notifier it sent the start message to took it: nothing it sends gets through
  then, so it ends and the service manager starts it again.
- A state file `serve` cannot read when it starts (its mode forbids it, for example) does not end
  it. `serve` logs a warning, says in the start message that its state could not be read, and keeps
  running, because a watchdog that stopped could not say why. Every pass tries the file again, so
  it carries on by itself once the file is readable. After
  `failing_passes_reported_at` failed passes in a row (`[watchdog.alerts]`, 3 as shipped) it sends
  the failing-passes report, with the error in it. Only what `serve` checks before it starts ends it with exit 78:
  among them a state directory this user may not write and a lock file another user owns.
- `muted_kinds` is spelt with the finding kinds, as `[watchdog.repair] kinds` spells them. It
  refuses a kind that never alerts: the configuration is refused (exit 78).
  `notifier-failing` is reported through the other notifiers, so muting it on the only working
  one silences it.
- A notifier with every message off is not watched for health: it is never sent anything, so its
  failing streak could never end. Its `repairs` level counts only while `[watchdog.repair] enabled`
  is on, whichever kinds are listed (a dry run too): with every repair off, a notifier
  with every other message off counts as one with every message off. Its `wifi_report` level counts
  only while `[watchdog.wifi] enabled` is on, in the same way. Its streak is dropped at the
  next start or pass, and no `notifier-failing` alert or `self-check` problem is raised for it.
  Turn a message back on and it starts fresh: if it still fails, it alerts again after 3 failed
  deliveries in a row (`notifier_failing = 3`). An earlier `notifier-failing` alert for it is
  closed with a "fine again" recovery through the other notifier, as for a removed notifier. A
  notifier that carries some parts keeps its streak in a pass that sends it nothing: it learns
  nothing from that pass.
- `test-alert` ignores these levels: it always sends its test message through each notifier.
  So does `mail-preview --send`, which sends its worst case through the email notifier.

The old `[watchdog.heartbeat] start_message` key is refused (exit 78) with a message naming
`start` in the two tables above.

When every message is off for every configured notifier, serve sends nothing and keeps running. It logs one
warning when that is so at its start, by the files or by settings changed without a file; when a change
switches the last message off while it runs, its log names only the changed settings. `self-check` lists a
`sends-nothing` problem (exit 1) when the files say so and no change switches a message on; what only a
change causes it shows and does not count as a problem.

```toml
# email gets no recoveries, never hears about "unreachable", and gets the Wi-Fi report every day
[watchdog.messages.email]
recoveries = "never"
wifi_report = "always"
muted_kinds = ["unreachable"]
```

---

## The hourly floor: at most one message an hour per notifier

`[watchdog.alerts] min_interval_s` (default `3600`, `0..86400`, in `63-watchdog-alerting.toml`) is the least
time between two messages of one kind to one notifier, whatever is due. Each notifier keeps two
floors of that interval:

- The message floor holds every message but the start message and the daily Wi-Fi report (or the
  message that it could not be made): pass messages (alerts,
  recoveries, the summary, notes, repair reports) and the failing-passes report. The cooldown
  bounds each fault on its own; this floor bounds their sum, so a speaker that drops off and comes
  back every pass, or passes that fail and complete in turn, reach each notifier at most once per
  interval.
- The start floor holds the start message only, whatever it carries (the time serve was not
  running, a corrupt notice, or both). A service manager restarting serve every minute sends each
  notifier at most one start message per interval.

The daily Wi-Fi report has its own limit, one a day. It does not wait for the message floor, and an
alert that falls due in the hour after it is sent at once. Whatever else is due when the report goes
out is in the same message, which then counts against the message floor. When the notifier refuses
that message, the rest of it is sent alone in the same pass; it does not wait for the floor either,
and counts against it once taken.

A message counts against its own floor only: a restart (a deploy, `install-service`) does not
delay an alert that falls due right after it, and an alert does not delay a start message. `0`
switches both floors off and sends every message at once.

A message a floor holds back is not lost:

- What a pass's message carried stays owed in the state, and the notifier's next message carries
  whatever of it is still true. An alert that fell due stays owed even when its fault clears before
  the floor opens; it then goes out together with its recovery ("fine again") in one message. A
  recovery whose fault came back before it went out is not sent, as without the floor: the owner
  still holds the alert.
- A held start message or failing-passes report is named (its subject and time) at the top of the
  notifier's next message of either kind. When nothing else has named it once its own floor opens,
  that note goes out on its own, with the subject `[<site>] soundtouch-watchdog: <n> message(s) held
  back`, and counts against that floor.
- A start message that carries a corrupt notice is gated by the start floor too. When it is held,
  the notice stays owed and rides the first pass's message, which the message floor gates.
- A held message does not stop the dead-man heartbeat: nothing that was sent went missing.
- Both floors are kept in the state file, so a restart does not reopen them; a notifier that
  failed to take a message keeps its floors as they were, so the next message may go at once.
- A start message the start floor holds back is not checked for delivery: serve exits 75 only when
  a start message it sent was taken by no notifier.

---

## Unreachable speakers: one alert per speaker, or one for the site

`[watchdog.alerts] unreachable_scope` (default `"speaker"`, in `63-watchdog-alerting.toml`) says
what one `unreachable` streak, alert and cooldown belong to:

- `"speaker"`: each speaker has its own. Two speakers that go away an hour apart send two alerts,
  each after its own `thresholds.unreachable` passes, each with its own cooldown.
- `"site"`: the site has one, as a preset guard keeps it. Every pass that finds at least one speaker
  unreachable grows it, whichever speaker that is, so two speakers taking turns make one streak.
  At `thresholds.unreachable` passes (18 by default) the alert is held for `confirm_hold_s` and sent
  if the recheck still finds any speaker unreachable. It names every speaker unreachable in the
  pass that sends it, under "Site", as `Speakers: <names> (<what each one did>)`. It clears on a
  pass that read every expected speaker and found none unreachable, which sends one recovery,
  `Speakers: unreachable, fine again`; a pass that could not read every expected speaker holds it.
  After an alert, `cooldown_s` holds back the next one for the whole site, whichever speaker it is.

Changing the setting drops the `unreachable` streaks kept under the other scope, without a message:
a lasting outage starts a new streak under the new scope and alerts again once it reaches the
threshold. `check` is not affected: it reports every unreachable speaker on its own.

While a speaker's `wifi-link` alert stands and its link is still bad, its `unreachable` alert waits,
and it does not count towards the site's one: see "The Wi-Fi link alert".

---

## The service's BMX registry: three findings, and what none of them sees

A speaker fetches internet radio and TuneIn from the base URLs the service's BMX registry
(`/bmx/registry/v1/services`) hands it. Every pass (the station pass too) reads that registry once,
next to the device list, and judges its `LOCAL_INTERNET_RADIO` and `TUNEIN` entries. Each finding has its own
key and threshold in `[watchdog.thresholds]` (`63-watchdog-alerting.toml`):

- `registry-unreadable` (`registry_unreadable`, 3 passes): the service answers, but its registry
  cannot be fetched or parsed (a 404, an error status, a body that is not the registry, such as a
  JSON object without `bmx_services`; a present empty list lacks both entries instead). The alert
  names why. A pass with the service down is `service-down`'s alone: it neither grows nor clears
  this streak, so one outage never sends both alerts.
- `registry-entry-missing` (`registry_entry_missing`, 2 passes): the registry lacks one or both
  entries; the alert names which. It is judged on every pass that read the registry, whether or
  not a speaker answered.
- `registry-foreign` (`registry_foreign`, 2 passes): an entry names a host that neither
  `service_url` nor any answering speaker's `margeURL` names. A pass that hears no speaker judges it
  only when the registry names `service_url`, and holds it otherwise.

None of the three is a `self-check` problem: they describe the service, not this install, so they
never fail `install-service`.

Known limit: an entry on a Bose cloud host (`content.api.bose.io` and the other Bose names) is
never judged foreign. That is what AfterTouch advertises in its DNS mode, where the site's
resolver sends that name to the service, and whether DNS mode is on is behind the admin gate the
watchdog does not read. So a registry that advertises a Bose host while DNS mode is off, which
sends the speakers to Bose's servers for radio, raises no registry finding.

---

## Repair: the account (presets)

With repair enabled and `account-short` in `[watchdog.repair] kinds` (the default), every regular
pass keeps a view of each account it found short and repairs at most one account per pass. For each
button the account's stored preset copy lost while every speaker of the account still holds it, the
repair adopts the speaker's own preset into that copy (one adopt call per button). It runs only once
the finding is confirmed (`alerts.confirm_hold_s`, which must be above 0), every speaker of the
account holds the button with the same station, the preset points at `speaker_service_url`, and the
account has stood unchanged for `quiet_s`. Its record is saved before the first write, so a process
stopped during the repair leaves it behind. A later regular pass at least the last `verify_after_s`
old judges what it wrote from its own readings: `held` (the account's `account-short` alert is not
sent; at `repairs = "always"` the repair's report is sent instead, at `"on_error"` nothing is, and only
the log has it), `did-not-hold`, `spread` (another speaker lost a button) or
`not-verified`. A repair that did not hold, spread, or was interrupted latches automatic account
repair off: every message and the start message say so, and `self-check` shows it, until
`soundtouch-watchdog repair-reset` clears it. Each account is repaired at most once per
`[watchdog.repair] window_s` (6 hours by default); a dry run's window keeps only another dry run
from planning the same account again. Every outcome, a dry run's "would adopt" included, makes a
preset repair report for the account. The `repairs` message level says which are sent: at `"on_error"`,
the default, all but `held`.

A host clock that goes back does not stretch these waits by the length of the jump, and one that is
behind for a while (a host that starts before its time is set) does not end them early. A repair
dated later than the host's clock counts from the first pass that sees it so: its window, its
judgement and the hour a silent speaker is waited for end that much after that pass, or later by the
time between two passes when the clock walks past the repair's own time meanwhile. Once the clock is
set right, the repair's own time counts. A store of the `short` repair and a POWER press follow the
same rule, and so do `quiet_s` and each button's wait for its confirm hold, every one of them by its
own time: a button lost while another waits is never counted from before the pass that saw it lost.
What the watchdog cannot see is a jump forward of a clock that starts to run ahead, was already
behind when the repair was made, passed the repair's own time while it was behind, or is set forward
and still reads before that time: the next repair can then come too early, by at most the size of the
jump.

An alert's confirm hold (`alerts.confirm_hold_s`), which a first repair waits for too,
is measured by `serve` in the time that passed, so a host clock set forward or back meanwhile
neither ends it early nor stretches it by more than the time to the next pass. What `serve` measured
ends with its process: a hold that began before a restart is taken as the state file has it, so a
clock that was behind before the restart and is right after it can still end that hold early. The
`repair` command is a process of its own and reads the state file too: run after the clock was set
right and before the next pass of `serve`, it can take a hold for over that is not. Time the host
spends suspended does not count, so a hold goes on for what was left of it after the host wakes.

What it needs, each refused at load or at start (exit 78) otherwise:

- `speaker_service_url` set, and `alerts.confirm_hold_s` above 0.
- One configured notifier that carries both the `account-short` alert and the repair reports, a
  dry run included. `serve`, `self-check` and `repair` refuse otherwise with: "repair.enabled with
  account-short in repair.kinds needs one configured notifier that carries both the account-short
  alert and the repair reports ([watchdog.messages.<notifier>]: alerts on, account-short not in
  muted_kinds, and repairs on): no account is repaired without an alert, and whoever gets that alert
  must also be told of a repair that failed, so without both on one notifier a failed preset repair
  could go unreported".
- A live account repair (`[watchdog.repair] dry_run = false` and `[watchdog.repair.account]
  dry_run = false`) needs `repair.repair_budget_s` to cover a repair of all 6 preset buttons (the
  re-read, 60 s; 6 adopt calls, 180 s; `settle_s`, 5 s): 245 s at the default timeouts, with
  `intervals.pass_deadline_s` at least 441; beside a dry-run clock repair 275 s (deadline 471);
  beside a live clock repair 340 s (deadline 536, `intervals.site_pass_s` at least 607). The 150 s
  default refuses all three. A dry-run account repair reserves the same figure, so
  it never reports a plan the live repair would be refused for: `serve` warns at start when the
  budget cannot carry it, and each pass refuses such a plan `no-time`. An account read in more than
  one wave of `timeouts.max_parallel` speakers needs more: a plan the whole `repair_budget_s` can
  never carry is refused `budget-too-small` on every pass, and the account's alert names the
  budget and deadline to raise. With Wi-Fi sampling on, the least `intervals.site_pass_s` is 30 s
  more than stated here (see "Wi-Fi sampling").

`soundtouch-watchdog repair --speaker <id|ip> [--dry-run] [--json]` repairs one speaker's account
now, with the code a pass repairs with. It reads the site, then waits without the state lock, and
only when waiting can let the repair be made: until `quiet_s` from that read and every faulty
button's confirm hold have passed. A fault only a `serve` pass can confirm (no pass has found it
yet, or none has armed its confirm hold) is not waited for: the run refuses it `not-confirmed` at
once, saying a serve pass confirms it and `repair` can be run after that. A fault back inside its
alert cooldown is not waited for either: the run refuses it `in-cooldown` at once, saying when the
cooldown ends, that a serve pass after that confirms the fault, and that `repair` can be run after
that pass. With `short` listed, a `short` fault of the account is waited for and judged by the
same rules as an `account-short` one, and a line refusing it says so (`..., short fault: ...`).
Then it takes the state lock, waiting for another process that holds it, and under the pass
deadline reads again and judges the latch and the account's window. What a pass saved of the
account during the wait counts as it would for a pass: a button a pass saw healthy and that was
deleted again waits its own confirm hold. A speaker the read under the lock finds in another
account is refused ("the speaker moved to another account during the wait; run repair again").
The speaker is named by its device id (in any case) or its address, among the speakers the service
lists, those read and every last-known-good; an address more than one speaker answers to is
refused, naming each, and a speaker found that names no account is said apart from one not found;
a name is not matched ("not found: ... (name a speaker by its device id or its IP address)"). The output names the speaker found. No repair is verified inside the run that made
it: a live run ends `not-verified`, leaves its record for the next regular pass to judge and report,
and prints the time from which that pass judges it (the repair's time plus the last
`verify_after_s`); `--dry-run` writes and saves nothing. While account repair runs dry, `serve`'s
own dry-run record of the account refuses `repair --dry-run` as it refuses a pass's dry run:
`in-window` inside its `window_s`, `report-owed` until its report is sent. It refuses (exit 78)
while account repair is off, `--dry-run` included, and without `--dry-run` while no preset writer
is live (the account repair's, and with `short` listed the short repair's; the message names the
switch of each listed one). Each writer goes live on its own switch, so without `--dry-run` a
repair it plans of a kind whose writer runs dry is refused too (exit 78, `result: refused: the
account-short repair it planned runs dry: ...` naming that writer's switch, `not-live` in
`--json`), and nothing is written or saved.

Settings changed without a file count as they do for `serve` ("Changing settings without a file"). While a
change pauses the `account-short` or the `short` repair, the command makes neither, `--dry-run` included, and
refuses with exit 78, as it does for the same levels in the files; the message names the changed setting and the
`settings reset` that undoes it. A change made while the command waits ends the wait with the same refusal. If
`settings.json` cannot be read, the command repairs nothing and exits 2: `serve` goes on with the changes it last
read, and only `serve` knows them. A damaged file or one of a newer version holds no change, so the files count.

Exit 0 a repair made (not verified yet) or, with `--dry-run`, planned, or nothing to
repair (the read under the state lock saw the account whole and found no account-short fault on
it, nor a `short` one while `short` is listed: `result: nothing to repair`, `nothing-to-repair` in
`--json`); 1 not repaired (refused, or the
speaker not found, not told apart, naming no account or moved to another account during the wait);
2 could not tell, among it a read under the state lock that found no fault but did not see the
account whole (`result: could not tell: the read under the lock did not see the account whole`,
naming the speakers it could not judge; `could-not-tell` in `--json`, with them in `unseen`), and a
`settings.json` that cannot be read; 70 past the deadline; 78 configuration, a repair a changed setting
pauses included.

`soundtouch-watchdog repair-reset [--json]` clears only the latch that stood when it started and
removes no repair record, so an account a repair touched keeps its window and a speaker still
to be judged is judged by the next pass. It takes the state lock like `repair`. A repair it finds
left in progress is turned interrupted and named, and, as when a pass finds one, its interruption
latches account repair off again: that repair may have written and was never judged. The output
says so and exits 1; read the interrupted repair's report (the next pass sends it), then run
`repair-reset` again. So after a crash in the middle of a repair it takes two runs, and a reset run
to clear another latch never clears that one by accident. A POWER press it finds left in progress
is turned interrupted the same way and named as a press, by its speaker (`interrupted_presses` in
`--json`, beside `interrupted`, which lists account repairs only). `interrupted_presses` appears
only when it lists something, as `self-check --json`'s `presses_in_progress` does, so a state
without a press prints the JSON 0.2.0 printed. It releases no speaker a POWER press holds:
`release-speaker` does that, by name. It logs and prints who ran it and when:
the name is `SUDO_USER`, else the login name, else `uid N` when neither names the user (a
container run as a bare user id), with control characters taken out; anyone can set the first
two, so it is a name, not proof of identity, and a missing name never fails the reset. Exit 0 reset or nothing latched off, 1 latched off
again by a repair found in progress, 2 could not tell, 70 past the deadline, 78 configuration. Run
both as the user `serve` runs as: they use the state file `serve` created. While one of them, a
`serve` pass or `accept` holds the state lock, the others wait and say once "waiting for the state
lock <path>: another process holds it (a serve pass or another watchdog command)".

`soundtouch-watchdog release-speaker <device id> [--json]` releases the one speaker named from the
hold a POWER press that did not clear it keeps on it (see "Repair: a wedged speaker (POWER)").
Restart the speaker first; the device id is the one `self-check` lists on its "repair held" line
(`held_speakers` in `--json`). It takes the state lock like `repair-reset`, keeps the press's
record, so the speaker is not pressed again before that press's `window_s` ends, and logs and
prints who ran it and when, named the same way. A report of that press no notifier has taken yet
says the speaker was released instead of naming the manual step. A device id is 1 to 64 letters
and digits, matched in any case. Exit 0 released, 1 that speaker is not held (the output lists
the held ones, `held` in `--json`), 2 could not tell (a malformed device id among it), 70 past
the deadline, 78 configuration.

A state file that has to be replaced (it could not be read and was moved aside) starts with
automatic account repair latched off (`state-replaced`) while account repair is on, a dry run
included: the file moved aside may have held a latch or a repair in progress. The choice is made by
the configuration at the moment the file is replaced: a file replaced while account repair is off
starts unlatched, and switching account repair on later starts without the latch or the record the
moved-aside file may have held.

---

## Repair: a wedged speaker (POWER)

A wedged speaker answers, but its `/now_playing` reports `SETUP` or `EVENT_IN_WRONG_STATE`, and
it plays nothing until POWER is pressed or its own timer ends that state. With `wedged` in
`[watchdog.repair] kinds` and repair enabled, `serve` looks at every speaker once a minute between
its passes (`[watchdog.repair.wedged] look_every_s`, 60 s): two small requests each, for its id and
for what it plays. Once a speaker has read wedged for `press_after_s` (180 s) without a break, a
pass runs at once to press it. One that comes back stuck from a power cut is pressed about four
minutes later, if it kept its address; with a new one, the looks find it after the next pass. The
wait starts again when a look finds the speaker free or gets no answer, when a pass between two
looks took longer than about five minutes, and when `serve` restarts. So with a value far above
180 s, a speaker that misses a look now and then may never be pressed.
`soundtouch-watchdog check` does not do any of this.

Putting a speaker into setup yourself, to pair it or to join it to a Wi-Fi, looks the same to the
watchdog: POWER ends it after `press_after_s`. Raise that value first, or switch this repair off
until you are done.

A pass may press POWER once on one wedged speaker:

- only when the looks found it stuck for the whole of `press_after_s`, with or without a confirmed
  `wedged` alert; an alert still in its cooldown holds the press back. (`check` does not look, so it
  presses for an alert confirmed on that pass: threshold 2 and the confirm hold.) Only on a
  speaker the pass read, outside the repair latch, outside the window of the
  speaker's own last repair step and of its account's preset repair; at most one speaker per pass.
  A press that may have reached the speaker is the pass's one repair (one repair per pass,
  site-wide): no account is repaired on that pass. Several stuck speakers are pressed one look
  apart; when the read after a press could not tell what it did, the others wait until a later site
  or station pass has judged it: up to an hour when that speaker no longer answers, or answers
  without its radio source ready;
- only after two reads `[watchdog.repair.wedged] settle_s` (5 s) apart both read wedged: a read
  that does not, or gets no answer, ends the repair "cleared" and sends no key, since POWER is a
  toggle and a speaker that left setup by itself must not be switched. A cleared step, or a press
  that was never sent, sent no key: it leaves the pass's account repair free, and it holds the
  speaker back for one judging age, the last `verify_after_s` of `[watchdog.repair]`, not for
  `window_s`. A pass inside that age (a recheck) does not read the speaker for a press; the next
  regular pass does, since that age is shorter than a pass. So a read that missed a really wedged
  speaker costs it one regular pass, and a speaker flapping in and out of setup can be read again on
  every regular pass (under `serve` only once the looks found it stuck for the whole wait): the
  budget carries those reads beside the account repair (below), so the account repair keeps its
  pass. A cleared step of a dry run never holds back the first live press. Until the speaker may be read again, its `wedged` alert carries
  a note saying why it was not pressed and when it may be tried again. A dry run's report line
  says it would have pressed POWER, and a press never sent says so;
- a press is a press and a release; `settle_s` later the speaker is read once more. A speaker that
  woke into playback (its own station, or another speaker's stream: the house zone) ends the
  repair "woke", latches the preset and POWER-press repairs off until
  `soundtouch-watchdog repair-reset`, and is reported urgently, naming the speaker whose stream it
  plays by name and device id. Every line that announces the latch names only the repairs `kinds`
  lists (without `wedged`, the words 0.2.0 used), and where `clock-reset` is listed says the clock
  repair is not latched and keeps running. Any other press is judged by the
  first later regular pass old enough (the last `verify_after_s`), before that pass presses any
  speaker: "woke", with the same latch and urgent report, when that pass reads the speaker playing
  and the read `settle_s` after the press could not tell (no answer, nothing named, or still
  wedged: a box that wakes later than the settle); a press that read saw in standby worked, so
  playback that pass reads (a person may have started it) does not end it "woke". "held" when the
  speaker answers as itself with its radio source READY, not wedged and not woken; "did not hold"
  when it is still wedged, "not verified" when no pass read it well enough to judge within an hour;
- a press that did not hold, or was not verified, holds its speaker: POWER is a toggle, so the
  watchdog does not press that speaker again, however long ago the press was. Its `wedged` alert
  keeps going out with a note saying so and naming the manual next step: restart the speaker (pull
  its power plug, then plug it back in), then run `soundtouch-watchdog release-speaker <device id>`.
  `self-check` lists every held speaker; `repair-reset` releases none;
- a speaker is pressed at most once per `[watchdog.repair] window_s`; a press holds the speaker's
  `wedged` alert until it is judged, and every ended press makes one report, sent as the `repairs`
  message level says (at `"on_error"`, the default, not when the press held).

`[watchdog.repair.wedged] dry_run` defaults to `true`, so the wedge repair stays a dry run (the
two reads, no key) until it is set to `false` as well as `[watchdog.repair] dry_run`. With
`wedged` listed, the load refuses `alerts.confirm_hold_s = 0`, and a `repair_budget_s` below one
press: three reads and the press (4 x `timeouts.speaker_budget_s`) and two settles, 130 s at the
default timeouts, after the clock step's share when `clock-reset` is listed too. Beside a dry-run
clock repair that is `repair_budget_s` at least 160 s and `intervals.pass_deadline_s` at least 356 s,
more than the default budget of 150 s, so listing both kinds is refused until you raise it; with
the clock repair live, `repair_budget_s` at least 225 s and `intervals.pass_deadline_s` at least
421 s at the default timeouts. A wedge step that sent no key leaves the account step the rest of
its pass, and its back-off is shorter than a pass, so beside an account repair the budget covers
both steps in one pass: the press is counted before the account repair's share (the load refuses a live account
repair below it, and `serve` warns of a dry-run one), so at the default timeouts it needs,
beside a live account repair, `repair_budget_s` at least 375 s (`intervals.pass_deadline_s` at
least 571 s, `intervals.site_pass_s` at least 642 s), and with the clock repair live too 470 s
(666 s, 737 s). With `short` listed as well, the account step reserves a store of every button, so
it needs 383 s (579 s, 650 s), and with the clock repair live too 478 s (674 s, 745 s): a store of
six buttons by the short repair, live or dry, takes 252.5 s at the default timeouts, more than the
245 s of six adopts. With Wi-Fi sampling on, each least `intervals.site_pass_s` is 30 s more.
`serve` and `self-check` refuse `wedged`, exit 78, when no notifier carries both:

> repair.enabled with wedged in repair.kinds needs one configured notifier that carries both the
> wedged alert and the repair reports ([watchdog.messages.<notifier>]: alerts on, wedged not in
> muted_kinds, and repairs on): whoever is told that a speaker is stuck must also be told of a press
> that failed, so without both on one notifier a failed POWER press could go unreported

## Repair: a speaker short of a button (store)

A speaker is `short` when its presets lack a button the account's stored copy holds for it, or a
button both lost that it held before. With `short` listed beside `account-short` in
`[watchdog.repair] kinds` and repair enabled, the account step may store the button back on the
speaker itself (`POST /storePreset` on the speaker's port 8090):

- only for a `short` alert the alert policy confirms, in the account step, after any
  `account-short` repair (one preset repair per pass, site-wide; a pass that pressed POWER repairs
  none), and only while the account's copy is whole: a copy that lost a row is the account
  repair's first (`copy-thin`);
- from the speaker's own row in the account's copy while it still holds the button, unless another
  speaker holds a different station on that button (`account-diverges`); another speaker that
  lost the same button does not stop it (whether the account's sharing puts the button back there
  too is not known, see below), so of two speakers short of one button one is stored, and the
  other, if it still lacks the button, only once the account's repair window (`window_s`) has
  passed; when the copy lost it too, from the rows of the account's other speakers, only if every one of them holds the
  button, holds the same station there, answered on every pass since this speaker last held it
  (`peer-missed-pass`), and held the same set of buttons then (`set-differed`); a speaker that
  never held the button is refused (`no-source`), as is a station the other speakers disagree on
  (`account-diverges`); a host clock set back behind any of those passes forgets them all, so a
  button lost before that is refused `no-source` too;
- each store re-reads the account first and refuses if a speaker lost the button meanwhile (the
  delete reaching the speakers one by one); stores go 1.5 s apart, and the repair waits
  `[watchdog.repair] settle_s` after the last; a store the speaker answers 2xx with an `<errors>`
  document, or with a status neither 2xx nor 4xx, stops the repair and is not reported as stored,
  but counts as one that may have written, so the next regular pass judges it;
- the next regular pass old enough (the last `verify_after_s`) judges it: held once the speaker's
  own button holds the station written, the account's copy read through every speaker holds it,
  and every other speaker that held something on that button before the store holds it there; a
  store that spread or did not hold latches the preset repair off as an adopt does. Whether the
  account's share passes the store on to another speaker that lacked the button too is not known
  (decloud documents sharing to speakers that already hold the same presets, or none): one still
  lacking it is not counted against the store and stays `short`, stored on its own by a later
  pass. A store
  holds its speaker's `short` alert until it is judged, and each ended store makes one report, sent as
  the `repairs` message level says (at `"on_error"`, the default, not when the store held).
- a short refused for a reason no later pass lifts (`no-source`, `set-differed`,
  `peer-missed-pass`, `account-diverges`, `foreign-location`) is never stored: its `short` alert
  keeps going out with its fix line and a note saying why it was not stored, until a person puts
  the button back.

While `short` is listed (a dry run included), every pass keeps that record of each speaker: the last
pass it held each button, whether its set then matched the other speakers', and its run of
answering passes. `self-check` shows it on two lines, `short presence` and `peer restore`
(`data.state.short_presence` under `--json`): how many speakers some pass saw holding a button and
the latest pass that did; since when every answering speaker has answered (the newest run start,
the one a restore from peers waits on); and for how many speakers a button lost from the speaker
and its copy could be restored from the other speakers now, by the repair's own conditions, with
the first condition each of the others fails: no other speaker known on its account (a speaker
alone on it, or one the state file holds no account for), never seen holding a button (a speaker
counts as seen only while it answers as itself, its radio source is READY and it is not wedged, and
only for a button it holds), its last set unlike the other speakers', or another speaker that missed
a pass since. A button the speaker's own copy still holds is restored from that copy and needs none
of this. Before the first pass after a start with `short` listed it says none is kept yet. None of
it is ever a problem: what it shows is a condition of the site, so it never makes `self-check` exit
non-zero or `install-service` fail. Without `short` listed, `self-check` shows none of this.

`[watchdog.repair.short]` (shipped in `66-watchdog-repair.toml`) holds its own switch:

| Key       | Type    | Default | What it sets                                                         |
|-----------|---------|---------|----------------------------------------------------------------------|
| `dry_run` | boolean | `true`  | Hold the short repair dry while `[watchdog.repair] dry_run` is false |

It writes to a speaker's own buttons, so it stays a dry run (the re-read, no store) until it is set
to `false` as well as `[watchdog.repair] dry_run`; `[watchdog.repair.account] dry_run` does not
hold it, nor it the account repair. The load refuses `short` without `account-short`, and sizes
`repair_budget_s` by the larger of an adopt and a store of all six buttons, never their sum: a
store is the re-read, six `storePreset` calls each bounded like one speaker read
(`timeouts.speaker_budget_s`), five gaps of 1.5 s and the settle, 252.5 s at the default timeouts
against the adopt's 245 s. So with `short` listed, a live preset repair needs `repair_budget_s` at
least 253 s (`intervals.pass_deadline_s` at least 449 s), and a dry run below it is warned of.
`serve` and `self-check` refuse it, exit 78, when no notifier carries both:

> repair.enabled with short in repair.kinds needs one configured notifier that carries both the
> short alert and the repair reports ([watchdog.messages.<notifier>]: alerts on, short not in
> muted_kinds, and repairs on): no button is stored without an alert, and whoever gets that alert
> must also be told of a store that failed, so without both on one notifier a failed preset store
> could go unreported

## Repair: the speaker clock

Repair is off by default and acts only on the kinds `[watchdog.repair] kinds` lists:
`account-short` (the default), `clock-reset`, `short` (only beside `account-short`) and `wedged`
are the only kinds it accepts; the clock repair needs `kinds` to list `clock-reset`. Each kind has
its own `dry_run` beside `[watchdog.repair] dry_run` and runs live only when neither says dry run:
`[watchdog.repair.clock] dry_run` defaults to `false`, so the master switch alone makes the clock
repair live, while `[watchdog.repair.account] dry_run` defaults to `true`, so the account repair,
which writes account-wide, stays a dry run until it is set to `false` as well. `serve` names each
listed kind as live or dry run in the text of its start line, for example
`serve started; repair: account-short dry run, clock-reset live`; its start message and `self-check`
list the same. The `[watchdog.repair]` keys `settle_s`, `verify_after_s` and `quiet_s` belong to
the account repair: `quiet_s` is how long an account must stand unchanged before
it is repaired, `settle_s` how long the repair waits after its writes, and the last
`verify_after_s` the minimum age of a repair before a later regular pass judges what it wrote
(nothing is verified inside the repair's own pass). Only the last entry of `verify_after_s` is
used; the earlier ones are accepted and not read. A speaker that answers as itself with its
radio source READY and not wedged, and lost a button it held before the write, makes the repair
"spread" even while the service's copy cannot be read; whether the written buttons held waits for
the copy. A speaker still not judged an hour after the repair is no longer waited for, whether it
never answered or answered without a reading a pass could judge (radio source not READY, wedged,
or its copy in the service unread), but only once a regular pass has looked at the repair at the
minimum age or later: the first such pass judges however late it comes (a long `site_pass_s`, a
watchdog that was down, a clock that stepped forward), so the account can stay held past the hour
until then. A speaker given up ends the repair "not verified" with the detail
`<ids> not judged within 3600 s of the repair: given up`; it latches nothing, and the account's window from the
repair is all that holds it. A repair none of whose writes can have reached the service (never
sent, refused, or asking for credentials) keeps nothing: no window, and the next pass may try
again; its log line is a warning when the service itself refused or asked for credentials, which
repeats every pass until a person acts.

`[watchdog.repair.account]` (shipped in `66-watchdog-repair.toml`) holds the account repair's own
switch:

| Key       | Type    | Default | What it sets                                                           |
|-----------|---------|---------|------------------------------------------------------------------------|
| `dry_run` | boolean | `true`  | Hold the account repair dry while `[watchdog.repair] dry_run` is false |

A `clock-reset` is set right over ssh on the first pass that finds it: the watchdog reads the
speaker's clock again, and if it is still off, logs in to the speaker and runs `ntpd -q -n -p <source>` there, one
source after the other until one succeeds, then reads the clock once more to see that it held. It
does so as `[watchdog.repair.clock]` (shipped in `66-watchdog-repair.toml`) and `[watchdog.ssh]`
(shipped in `68-watchdog-reachability.toml`) say. The sources are the
`ntp_servers` in order, then this host's default gateway (from `ip route show default`; skipped
when there is no `ip` or no default route), then `fallback_server` (`pool.ntp.org` by default; empty
for none), each tried once.

| Key               | Type    | Default          | What it sets                                                                          |
|-------------------|---------|------------------|---------------------------------------------------------------------------------------|
| `dry_run`         | boolean | `false`          | Hold the clock repair dry while `[watchdog.repair] dry_run` is false                  |
| `ntp_servers`     | list    | `[]`             | Servers tried first, in order, before this host's default gateway and fallback_server |
| `fallback_server` | string  | `"pool.ntp.org"` | The server tried last; empty for none, which needs at least one `ntp_servers` entry   |
| `ssh_timeout_s`   | integer | `30`             | The longest one ssh call to a speaker may take, 5..120 seconds                        |

The user it logs in as and the ssh program are `[watchdog.ssh]`'s (see "Logging in to a speaker
over ssh" below).

- Each `ntp_servers` entry and `fallback_server` reach a shell on the speaker, so they are refused
  (exit 78) unless each is an IP address (no IPv6 zone) or a name of letters, digits, `.` and `-`
  that starts with a letter or digit, at most 253 characters (`fallback_server` may also be
  empty). `[watchdog.ssh] user` is checked as "Logging in to a speaker over ssh" below says.
- A clock-only repair (`kinds = ["clock-reset"]`) writes nothing to the service, so it needs no
  `speaker_service_url` and no `alerts.confirm_hold_s` above 0, and a `speaker_service_url` left
  set is not resolved at load. With `account-short` in `kinds` both are required again. An empty
  `kinds` is refused (exit 78) while `enabled = true`: such a repair repairs nothing.
  `intervals.pass_deadline_s` must cover the repair phase either way.
- `[watchdog.repair] repair_budget_s` is wall time from the start of the repair step: every clock
  read (a dry run's too), the gateway lookup and every ssh call count, and the step starts each one
  only while what is left covers it. A live clock repair is refused (exit 78) unless the budget
  covers one speaker: its re-read and verify read (2 x `timeouts.speaker_budget_s`), the 5 s
  gateway lookup and one ssh call (`ssh_timeout_s`), 95 s at the defaults; a dry-run clock repair
  is refused unless the budget is longer than one clock read (`timeouts.speaker_budget_s`). It
  must also be longer
  than `settle_s` plus the last `verify_after_s`, which is more than the account repair's phase
  needs (it waits only `settle_s` after its writes); the check stays so that an existing
  configuration loads, or is refused, as before. A speaker the budget
  can no longer reach in a pass gets no record and is tried on the next pass; the step logs one
  warning naming it. Each further source of a speaker is tried only while the budget still covers
  one more ssh call and the verify read, so a budget just above that minimum tries one source per
  speaker in a pass: a speaker stopped so after ssh got in ends `no-time` and waits `window_s`,
  one ssh never got in to is tried again on the next pass.
- A site replacing the old soundtouch-clock keeper sets `clock_tolerance_s = 60` in `[watchdog]`,
  which matches that keeper; the default `3600` reports only a clock far off.
- Each speaker is tried at most once per `[watchdog.repair] window_s` (6 hours by default), a dry
  run included. An attempt where ssh never got in (it could not connect, ran out of time, or could
  not be started) starts no window and is tried again on the next pass. An attempt stopped because
  ssh printed more than 64 KiB on stdout or 16 KiB on stderr (exit status 125) is not one: only
  an ssh that got in prints that much, so it starts the window like an ntpd that failed. A speaker whose last
  report no notifier has taken yet waits for that report.
- A host clock that goes back does not stretch these waits by the length of the jump. An attempt dated
  later than the host's clock counts from the first pass that sees it so: its window, and the wait
  before the next `not-connected` report, end `window_s` after that pass, or later by the time
  between two passes when the clock walks past the attempt's own time meanwhile. If the clock was
  only behind and is set right again, the attempt's own time counts. What the watchdog cannot see is
  a jump forward of a clock that starts to run ahead, was already behind when the attempt was made,
  or passed the attempt's own time while it was behind: the next attempt can then come too early, by
  at most the size of the jump.
- Every attempt is logged. Every result makes a report, and the `repairs` message level says which
  are sent: at `"on_error"`, the default, all but `held`; at `"always"` all. A report holds the
  clock before, each source tried with its exit status, the source used, the clock after, the
  result and when the speaker may be tried again. A speaker ssh never gets in to is tried on every
  pass, so a `not-connected` attempt that follows one already reported is only logged until
  `window_s` has passed since the reported one started; then the next one is reported again. Any
  other result makes its report at once. A report on its own is not urgent; a repair
  that did not hold leaves the speaker's `clock-reset` finding, which alerts as usual.

Switching it on, step by step:

1. Install an ssh client and `ip` on the host that runs `serve` (on Debian and Ubuntu, the
   `openssh-client` and `iproute2` packages). The systemd route (`install-service`) is the
   supported one; the Compose image has neither, see the derived-image recipe in
   `docs/examples/compose.yaml`.
2. Start with a dry run: `enabled = true` and `kinds = ["clock-reset"]` in `[watchdog.repair]`,
   `dry_run` left `true`, and `intervals.pass_deadline_s` raised to cover the repair phase (the
   example below). A dry run reads and plans as a live run would and reports "would run ntpd -q
   -n over ssh", but runs no ssh. On the systemd route, run `install-service` again after raising
   the deadline: the unit's `TimeoutStopSec` is sized from it, and a unit sized for the old one
   cuts short a stop that comes during a pass.
3. Watch the dry-run reports for a week (`repairs` in `[watchdog.messages.<notifier>]` must not be
   `"never"`), then set `dry_run = false`. The dry-run week shows
   which clocks the watchdog would set, and nothing about ssh: a dry run never runs it. A dry run
   starts the speaker's `window_s` too, so a speaker a dry run reported is tried live only once
   `window_s` (6 hours by default) has passed since that dry run.
4. Run `self-check` as the user `serve` runs as: while the clock repair is live it reports an
   `ssh-missing` problem (exit 1) when that user finds no program by the `[watchdog.ssh] binary` name.
   When it finds that program but not the `ssh-keygen` that goes with it (beside `binary` when that
   is a path), it logs a warning: the repair works without it, as it runs one ssh call at a time
   (with Wi-Fi sampling on, that is a problem too; see "Wi-Fi sampling"). It only looks the
   programs up; it does not log in to a speaker.
5. Only a live report from `serve` itself shows that ssh works where `serve` runs (its user, its
   `PATH`, its service sandbox). Before relying on the repair, for example before retiring a
   clock keeper (INSTALL.md), get one. By default a repair that held sends no report, so first set
   `repairs = "always"` in `[watchdog.messages.<notifier>]` for one notifier and restart `serve`. Then
   power-cycle one speaker and read the report of the next site pass, which must say `held`. After
   that the level can go back.
6. The first ssh to a speaker learns its host key into `known_hosts` in the state directory
   (beside the state file) and checks it from then on. ssh reads that path from its options, so
   while the repair is live a state directory holding `"`, `%`, `${`, or a backslash before a
   backslash or a quote is refused (exit 78): ssh would read it as another path.

**Resetting `known_hosts`.** A speaker reset to factory settings gets a new ssh host key, and the
next attempt fails. Its report then says, on its own `Fix:` line: "the speaker's ssh host key
changed; if it was reset, run: ssh-keygen -R <ip> -f <known_hosts>", with the speaker's address
and the path to the state directory's `known_hosts`, each quoted for a POSIX shell where it needs
to be. Run that only if you know the speaker was reset: a key that changed for no reason you know of
may be another machine answering on its address. Run it as the user `serve` runs as, for example
`sudo -u soundtouch-watchdog ssh-keygen -R 192.0.2.21 -f /var/lib/soundtouch-watchdog/known_hosts`
on the systemd route, so the file keeps its owner; the next attempt learns the new key.

```toml
# A clock-only repair, still a dry run: it says what it would do until dry_run = false
[watchdog]
clock_tolerance_s = 60

[watchdog.intervals]
pass_deadline_s = 346

[watchdog.repair]
enabled = true
kinds = ["clock-reset"]

[watchdog.repair.clock]
ntp_servers = ["192.0.2.123"]
```

---

## Logging in to a speaker over ssh

`[watchdog.ssh]` (shipped in `68-watchdog-reachability.toml`) says how every ssh the watchdog runs
logs in to a speaker: the clock repair's and the Wi-Fi sampler's (see "Wi-Fi sampling" below).

| Key      | Type   | Default  | What it sets                                                                                                                                                                       |
|----------|--------|----------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `user`   | string | `"root"` | The user ssh logs in to the speaker as                                                                                                                                             |
| `binary` | string | `"ssh"`  | The ssh client program: a name found on `PATH`, or an absolute path; refused (exit 78) when empty, holding a control character (NUL included) or a relative path such as `bin/ssh` |

- `user` reaches the command line of the ssh this host runs, as `user@<speaker address>`, so it
  is refused (exit 78) unless it is a name of letters, digits, `.` and `-` that starts with a
  letter or digit, at most 253 characters.
- A configuration that sets `ssh_user` or `ssh_binary` in `[watchdog.repair.clock]` is refused
  (exit 78), each with a message naming its key here: set `user` and `binary` in `[watchdog.ssh]`
  instead.
- A speaker's first ssh contact runs alone: while one ssh learns a speaker's key into
  `known_hosts`, no other ssh to a speaker not yet in that file starts, so no two append to it at
  once. Whether an address is in the file is asked of `ssh-keygen -F` until it says yes, then not
  again while `serve` runs (a changed host key asks again): the `ssh-keygen` beside `binary` when
  `binary` is a path, else the one found on `PATH`. A call that waits its whole timeout for
  another speaker's first contact ends as not started: ssh never ran, so the clock repair counts
  it as never got in and keeps no window for that speaker.

```toml
[watchdog.ssh]
user = "root"
binary = "/usr/bin/ssh"
```

---

## Wi-Fi sampling

`[watchdog.wifi]` (shipped in `68-watchdog-reachability.toml`) switches on and tunes the Wi-Fi
sampler: while `enabled` is true, `serve` probes every Wi-Fi speaker once per sample interval, a
TCP connect to its port 8090 and then one ssh call (logged in as `[watchdog.ssh]` says) reading its
link. Nothing is sampled while `enabled` is false, which is the default. Turn it on per site, in
that site's host configuration (`hosts/<hostname>.toml`, see "Configuration Layers"), not in a file
every site shares.

While `enabled` is true, `serve` starts the sampler right after its start message, on a thread of
its own beside the passes. Every Wi-Fi speaker of the set is sampled once per `sample_interval_s`,
on the wall-clock grid (each sample stamped with its grid minute), and each round is written to
`watchdog.sqlite` in the state directory (mode 0600, created by `serve`), which keeps
`retention_days` of samples: about 6 MB per speaker for 35 days at one sample a minute. A stop of `serve` waits for at most the probes of the round then
running, one speaker's `tcp_timeout_s + ssh_timeout_s`, which fits inside the stop timeout
`install-service` gives the unit. A `watchdog.sqlite` that a newer release wrote is left untouched:
sampling is off until `serve` restarts, an error line names the file and both schema versions, and
the passes run on. A sampler thread that ends any other way is logged as an error and started again
at the next site pass. While `enabled` is false, nothing samples and `watchdog.sqlite` is neither
created nor read.

| Key                      | Type            | Default   | What it sets                                                               |
|--------------------------|-----------------|-----------|----------------------------------------------------------------------------|
| `enabled`                | boolean         | `false`   | Sample the Wi-Fi speakers                                                  |
| `exclude`                | list of strings | `[]`      | Speakers never sampled, each by its name or its device id                  |
| `sample_interval_s`      | integer         | `60`      | Seconds between two samples of a speaker, on the wall-clock grid: 30..3600 |
| `tcp_timeout_s`          | number          | `3.0`     | Seconds port 8090 has to accept the connect: above 0, at most 30           |
| `ssh_timeout_s`          | integer         | `30`      | Seconds one ssh call to the speaker may take, whole: 5..120                |
| `max_parallel`           | integer         | `8`       | Speakers probed at once, 1..64; each next one as a probe ends              |
| `retention_days`         | integer         | `35`      | Days of samples kept: 1..365; a page can show 30                           |
| `report_at`              | string          | `"07:00"` | Local time the daily report is owed from, `"HH:MM"`; a stored change wins  |
| `report_days`            | integer         | `7`       | Complete days the report covers: 1..14, below `retention_days`             |
| `good_dbm`               | integer         | `-65`     | The weakest signal that is still good, in dBm                              |
| `fair_dbm`               | integer         | `-70`     | The weakest that is still fair, below `good_dbm`                           |
| `weak_dbm`               | integer         | `-76`     | The weakest that is weak; anything below is very weak                      |
| `report_unknown_minutes` | integer         | `120`     | Unknown minutes from which a day does not count as `OK`: 15..720           |
| `link_back_minutes`      | integer         | `10`      | Good minutes in a row that end a `wifi-link` alert: 1..59                  |
| `access_point_dns`       | boolean         | `true`    | Look up access points' names in the name service                           |
| `access_points`          | table           | `{}`      | Names given by hand, by radio address (BSSID); they win                    |

Which speakers are Wi-Fi speakers, the pass finds out: while `enabled` is true, every site pass
(and every station pass, which takes a site pass's place) asks each speaker it reads for
`/networkInfo`, within the speaker's own read budget, and records the set the sampler probes. A
speaker whose connected Wi-Fi interface is `wlan0` to `wlan9` joins the set with that interface;
one on its Ethernet port leaves it. A speaker that does not answer, or whose `/networkInfo` answer
fails, keeps what the last good answer recorded, with its name and address refreshed. A failed
`/networkInfo` never makes a speaker unreachable or changes any alert. A connected Wi-Fi interface
with any other name keeps the speaker out of the set and logs a warning that gives the name's
length, never the name, once a day per speaker; so does a speaker listed at an address ssh cannot
be given (an IPv6 scope id). `exclude` keeps a speaker out of the set and out of sampling, and the
pass does not ask it for `/networkInfo`. An entry names a speaker by its name, as written, or by
its device id, in either case; a speaker the service lists by its address alone is matched by the
name and id its own `/info` gives.

A speaker leaves the set once no pass has seen it for over an hour and two passes in a row missed
it: a pass sees the speakers the service's device list names and every speaker that answers. One the
list no longer names, read at its last address without an answer, is not seen, so a sold or replaced
speaker is probed for about an hour, or for two site passes when `site_pass_s` is over an hour. The
two passes decide in that case, and when the host's clock jumps forward past the hour between two
passes: the one pass after the jump retires no speaker on its own. A speaker that answers at an
address takes it over at once: the speaker the set held at that address before leaves the set, so
the sampler never logs in there expecting the old one. A speaker that left the set joins it again
on the first pass that finds it on Wi-Fi.

A speaker that refuses the probe's ssh, its connection (no ssh server listening) or its login (a
key it does not take), is recorded as not logged in, never as a lost minute: the link answered,
but nothing could be asked of it. The log warns about it once a day per speaker, naming it: "ssh
refused: enable ssh on it or add it to [watchdog.wifi] exclude". A connection that times out, or
a speaker that does not answer, is a lost minute.

Building the daily report may take 30 seconds, which `serve` adds to the time a pass has for
delivering messages. So switching sampling on makes the longest stop of `serve` 30 s longer (411 s
instead of 381 s at the defaults): run `install-service` again, which then sets `TimeoutStopSec=471`,
or raise `stop_grace_period` in a Compose file to 471 s. It also raises the least
`[watchdog.intervals] site_pass_s` by 30 s wherever this page states one: `pass_deadline_s` 536 needs
637 instead of 607.

Every value is checked whether or not sampling is on, so switching it on never meets a refusal the
shipped file hid. Besides each key's range, these are refused (exit 78):

- `sample_interval_s` that does not divide 3600: the sampling grid and the hourly cells must line
  up, so 30, 45, 60 or 120 load and 70 does not.
- `tcp_timeout_s` plus `ssh_timeout_s` not shorter than `sample_interval_s`, whether or not sampling
  is on: their sum is one speaker's worst case, which must fit in one interval. The refusal names
  the three values.
- While `enabled` is true, `tcp_timeout_s` plus `ssh_timeout_s` above
  `[watchdog.intervals] pass_deadline_s`: a stop of `serve` waits for the probes already running,
  and the stop timeout `install-service` gives the unit is never shorter than the pass deadline.
- While `enabled` is true, `report_days` not below `retention_days`: samples are deleted by age, so
  by the time of the report the first of `retention_days` days has lost its first hours.
- `good_dbm`, `fair_dbm` and `weak_dbm` not each below the one before it.
- An `access_points` key that is no radio address, the same address twice in another spelling, or a
  name that is blank, longer than 32 characters or holds an invisible character.
- While `enabled` is true, passes too close together for the 30 seconds a report may take (above).
- An `exclude` entry that is blank, or that holds a control character or an invisible formatting
  character; the refusal names the entry's position, not its text.

While sampling is on, as while the clock repair is live, the speakers' host keys are kept in
`known_hosts` in the state directory, so a state directory ssh would read as another path is refused
(see "Repair: the speaker clock"), and `self-check` reports an `ssh-missing` problem (exit 1) when
the user it runs as finds no program by the `[watchdog.ssh] binary` name, naming what needs ssh:
the clock repair, Wi-Fi sampling, or both. It reports an `ssh-missing` problem too when that user
finds the program but not the `ssh-keygen` that goes with it: without that `ssh-keygen` every ssh
call is a first contact and runs alone, so the speakers are sampled one at a time.

```toml
# In the site's hosts/<hostname>.toml: sample every Wi-Fi speaker but one
[watchdog.wifi]
enabled = true
exclude = ["Speaker 2"]
```

### The Wi-Fi link alert

While `enabled` is true, every pass reads the last hour of each Wi-Fi speaker's samples. A speaker
that lost more than `[watchdog.thresholds] wifi_link` minutes of it (20 by default, 1..59) is a
`wifi-link` finding: `27 of 58 Wi-Fi checks failed in the last hour (access point 5f@5300)`. A
minute is lost when ssh could not get in: the speaker did not take the connection, or took it and
then fell silent before the login. Its answers on port 8090 do not count here. A minute whose ssh
login was refused, or whose check failed for another reason, tells nothing about the link and counts
neither way. Both settings are minutes at every `sample_interval_s`: at 300 seconds, five lost
samples are 25 minutes. One lost sample alone is never enough, so at `sample_interval_s = 1800` both
samples of the hour must be lost, and at `3600`, with one sample an hour, this alert never comes.
`check` does not judge it either; `wifi report` shows the dropouts.

The alert is held for `confirm_hold_s` and repeated after `cooldown_s` like any other. It is over once
the samples of the last `link_back_minutes` minutes all got in, or once the hour could not have
lost too many even if every minute without a usable sample was lost, or when the speaker is found on
its network cable. While the samples cannot be read, or say too little, an open alert stays as it is;
samples that cannot be read are a warning in the log, once an hour. Switching sampling off, or
excluding the speaker, drops its alert without a message. So does taking the speaker out of the service
and accepting that: its alert ends about an hour later, and it raises no new one, whether AfterTouch
answers or not. A speaker AfterTouch lists but the watchdog never saw healthy raises a new one only while
AfterTouch answers.

**It holds the same speaker's `unreachable` alert back.** A speaker with a bad link also fails to
answer passes, and one fault should be one alert. So while the `wifi-link` alert stands and each pass
still finds the link bad, that speaker's `unreachable` alert waits. That holds for a speaker that is off
or without power too: it stays a `wifi-link` alert, repeated after `cooldown_s`, for as long as its
checks fail. Once the link is good again and the speaker still does not answer, its `unreachable` alert
goes out at the next pass, if it has reached `thresholds.unreachable` by then and is not inside its
`cooldown_s`.

With `unreachable_scope = "site"` a pass in which only such speakers do not answer does not count
towards the site's one alert, and the alert does not name them. When the link is good again, a speaker
that still does not answer starts to count then. The count is the site's, not a speaker's: passes
counted before the link alert stay counted, so the alert can come at another speaker's first missed
pass. A site alert that was sent, or was owed, before the link alert stays open until every speaker
answers.

The `unreachable` alert does not wait:

- when it was already owed before the link alert (one that was sent before is only not repeated);
- when the pass cannot say that the link is bad: the samples cannot be read, or too few of the last hour
  are there. The `wifi-link` alert then stays open as well;
- when some notifier is sent `unreachable` alerts but not `wifi-link` ones (`muted_kinds`): it would
  hear of neither, so nothing is held back for any notifier, and the log says so once.

The status socket shows a waiting one as `watched`.

A state file with a `wifi-link` entry cannot be read by a release that does not know the kind: going back
to 0.11.1 or older sets that file aside and starts with an empty state.

### The daily Wi-Fi report

While `enabled` is true, a report of the last `report_days` complete days is due once a day, with
the first pass at or after `report_at`. Who is sent it depends on each notifier's `wifi_report` level:

- `"always"`: it is sent every day, also when all is well.
- `"on_error"`, the default for email: it is sent only when a speaker's badge is not `OK` for the day
  it is about, or for an earlier day of the report nobody was told of. When no notifier is sent it, the
  log says so.
- `"never"`, the default for ntfy: it is not sent.

`report_at` is read in
`[watchdog.alerts] timezone`, else in the host's own zone; a container without `TZ` runs in UTC, so
name the zone there. The HTML mail draws, for each speaker, the last day hour by hour, the whole window
as a grid, the channels and access points it was on, and what happened; the plain text has the same
as letters and a table, with each day's median and weakest signal in dBm.

The speakers in most trouble on the last day come first, in the page and in the subject: those with
minutes without Wi-Fi, then those on Wi-Fi that did not answer, then those most of whose day is
unknown, then those that answered while on no Wi-Fi network, then those with at least
`report_unknown_minutes` unknown, then those without a signal reading, then the weaker signal first.

A speaker that is no longer measured, since it was put on the network cable, named in `exclude` or
taken off AfterTouch's device list, stays in the report until its last sample is older than the days
covered: after all others, with the badge `NOT MEASURED` and the day of its last sample, and not in the
subject. One that is only switched off or does not answer stays among the others: the watchdog still
tries to measure it. So a speaker you sold or put away stays there too, as not answering, until you
take it off that list or name it in `exclude`. When another speaker is found at the address of one that
is off, the one that is off counts as no longer measured until it answers again.

A speaker that did not answer for 15 minutes
or more in the day has the badge `! NO ANSWER`, unless it also had minutes without Wi-Fi: then the
badge is `DROPOUTS`. Fewer minutes stand in its figures only, since a healthy speaker misses a few a day.

The report says what it does not know. When for `report_unknown_minutes` (120) of the day or longer the
ssh login failed, the check failed or no sample was taken, the badge is `NO LOGIN`, `CHECK FAILED` or
`NO SAMPLES`, whichever took most of that time, never `OK`, and a report at `"on_error"` is sent; more
than half of the day does this whatever the setting is. So it is on the day sampling began, when it
began two hours or more after midnight, and after an outage of the watchdog's host that took two hours
or more of that day. Minutes without Wi-Fi and 15 minutes without an answer win over it, and up to half of the day so
do 15 minutes on no Wi-Fi network. From 15 unknown minutes in the day on, the subject names them, as
in `Speaker A lost 0 slow 0 (no login 1435 min)`. `CHECK FAILED` is a check that brought no usable
answer for another reason than a refused login, such as a failing `iw` on the speaker or no ssh program
on this host: the error stands under "What happened". `NOT ON WI-FI` is a speaker that let the watchdog log in and said
its radio is on no network, for 15 minutes or more: look for a network cable. `SIGNAL UNKNOWN` is a day
with none of these troubles in which no check named a signal.

In the plain text a day's `lost`, `slow` and links count checks. When minutes follow them on the line,
such as `not on Wi-Fi 120 min`, the counts are marked `(in checks)`.

Minutes stay right for days sampled at another `sample_interval_s` than today's: the report reads the
interval off the samples, up to 12 hours before its days and 3 hours after them. Samples do not say
when the setting was changed, so some cases stay open:

- Told as minutes without samples, though none was missed: the wait for the first sample after a change
  to a longer interval, which is less than that interval; a longer interval of which fewer than four
  samples exist yet; the first samples ever taken, when the setting changed within six of them; and two
  changes within 12 samples.
- Not told, though samples are missing: every second one (or every third, and so on) for 12 samples
  on end, or for most of the first 12 ever taken, which reads as a longer interval; and up to one
  longer interval right before a change to it.
- A single sample is taken at today's setting.

Each channel has its share of the whole window beside it, such as "43% of the 7 days". Time without
Wi-Fi counts for no channel, and neither does a gap of over 10 minutes (or over one
`sample_interval_s`, when that is longer) in which no sample names the channel, as without an ssh
login. So the shares can add up to less than 100%. The report says how much of the days they cover and,
for a speaker with several channels, the reasons for the rest.

- A day without samples is something wrong: its report is sent at `"on_error"` too, and says so in its
  subject.
- Switching sampling on makes no report about the past due: the first one is due at the next
  `report_at`. Switching it on again after a pause of a day or more makes one report due at once, if
  `report_at` has passed.
- After days without `serve`, or without a mail server, one report is due: for yesterday when
  `report_at` has passed, and before it for the day before, whose report is the one still owed. The
  next one is then due at `report_at` as usual. Every report names its day.
- Moving `report_at` or the time zone later on the same day does not send that day's report twice,
  and neither does a host clock that is some hours behind after a restart, still on the same day.
- When a mail server takes the report for some recipients and refuses others, it counts as
  delivered, like every message, and is not sent again. The log says how many of how many were reached.
- It has its own limit, one a day, apart from the hourly one: it neither waits for a message sent
  shortly before nor delays an alert that falls due after it.
- Large mail services cut a long mail off, so the page stays below 80,000 bytes, and with many
  speakers those in the least trouble keep a short card without charts. With the shipped 7 days that
  begins at about 11 speakers in a quiet week, and at about 6 when most hours have trouble; with 14
  days at about 8 and 4. Their figures are in the plain text and in `wifi report`.
- A notifier that refuses a message because of the report still gets the alerts in it. It is sent the
  rest of the message without the report in the same pass, in what the first send left of its time
  (`email_budget_s`, or ntfy's `timeout_s`), so a pass and a stop take no longer. What it then takes
  counts as delivered to it.
- There is no second send after a first one that used all of that time, or that ended without an answer
  (a timeout, a broken connection): the alerts could come twice. The notifier's next message then goes without the report, with whatever
  is still due. An alert another notifier took in the meantime is no longer due: the notifier that
  missed it is told only by a reminder (`cooldown_s`), and only by one that goes out without the report.
- A refused report stays owed and is tried again, with what is due by then, at most once per
  `[watchdog.alerts] min_interval_s`: a mail server that delivers the mail but loses its answer
  delivers one copy an hour, not one a pass. With `min_interval_s = 0` every second pass tries it.
- A report whose samples cannot be read (a locked or damaged database), or whose reading takes too
  long, is tried again just as rarely, and the alerts of the pass go without it. The log says why,
  once a day per reason.
- When a day's report still cannot be made an hour or more after the first try, a short message says
  so in its place, with the reason, to the notifiers whose `wifi_report` is not `"never"`: once for each day's report, and the
  report still comes if a later try works. While no report at all could be made since, the hour is
  counted from the first failed one, so on the next day the message comes with the first try. One damaged sample keeps every report away until it is
  older than the days covered, so the message then comes every day until that. After a restart of
  `serve` the hour begins anew, and the message can come a second time for the same day.
- With `wifi_report` on for both email and ntfy, the report counts as delivered once one of the two
  took it. When only the mail fails, that day's mail with the charts is not sent later: ntfy has the
  text, cut to what one message holds, and `wifi report` prints all of it.
- These waits are kept in memory: a restart of `serve` tries an owed report once more at once.

**Names of access points.** A speaker reports the radio address (BSSID) of its access point, not its
name. The report shows the name from `[watchdog.wifi.access_points]` when there is one. Else, with
`access_point_dns` on, it looks for the access point among this host's network neighbours: many
access points give their radios addresses that differ from their own network address only in the
last digits, by 2 at most. That is a rule of thumb taken from one maker's devices. When exactly one
neighbour is nearest, the name service is asked for the name of its address. To find a neighbour
the host has not talked to lately, one byte (UDP) goes to each address of the speakers' network
(at most 254, in the host's own subnet), at most once per report. All of it takes 5 seconds at most.
When it finds no name, the report shows the last two digits, such as `..1f`: look the full address
up with `wifi report --json` and name it by hand:

```toml
# In a TOML file; one access point has one radio address per band
[watchdog.wifi.access_points]
"00:00:5e:00:53:1c" = "hall"
"00:00:5e:00:53:1e" = "hall"
```

A container on Docker's own network, as in the Compose example, is not in the speakers' network and
finds no names there: name the access points by hand.

`soundtouch-watchdog wifi report` prints the plain text at any time, run as the user `serve` runs
as: the last `report_days` days, `--days N` days, or everything from `--since 2026-12-01` or
`--since 2026-12-01T14:00` on, always up to today's midnight. `--days` takes 1 to 365, and `--since`
a day before today, at most 365 days back; give one of the two, not both. `--json` prints every hour
and the first events of each day; a key ending in `_samples` counts samples, and `minutes` is a time.
An hour's `state` is `ok`, `changed`, or the word its time goes by in `minutes`, such as `not_reachable`.
`sample_interval_s` is today's setting, and `sample_intervals_s` of a day names those it was sampled
at. A link with `others` true stands for all the radios a speaker used past the twelfth and names
neither address nor channel. It exits 0 when there are samples in these days, 1 when there are none, 2
when it could not tell (no database yet, or one it cannot read) or refused `--days` or `--since`, 75
when the name in `repair.speaker_service_url` did not resolve now (try again later), and 78 for a
configuration to fix, no state file or one of another user included.

---

## The status socket: what other programs may ask

`[watchdog.api]` (shipped in `69-watchdog-api.toml`) sets up the Unix socket on which `serve` tells
another program on the same host how the site stands: the speakers, the open alerts, each Wi-Fi link
now and over the last day, week or month. A page such as soundtouch-zonemaster's shows them.
Nothing asked there reaches a speaker, and no answer holds a password, a mail address, an ntfy topic
or more of a URL than its host. What can be asked and what comes back is in
[docs/protocol.md](docs/protocol.md).

| Key                 | Type    | Default | What it sets                                                    |
|---------------------|---------|---------|-----------------------------------------------------------------|
| `enabled`           | boolean | `true`  | Answer other programs                                           |
| `socket_path`       | string  | `""`    | Where the socket is, an absolute path of at most 107 bytes      |
| `group`             | string  | `""`    | The group that may ask, beside root and the service's own user  |
| `max_connections`   | integer | `8`     | Callers answered at a time, 1..64; one more is told `busy`      |
| `request_timeout_s` | integer | `5`     | Seconds to send a question, and again to take the answer: 1..60 |
| `change_settings`   | boolean | `true`  | Let a caller change the settings of the next section            |

With `socket_path` empty the socket is `api.sock` in the directory systemd makes for the service,
`/run/soundtouch-watchdog/api.sock` for the default unit, so two units on one host have one each.
`install-service` writes a unit that makes it. Where nothing makes such a directory, as in a
container or after `serve` in a shell, there is no socket until a path is given, and one line in the
log says so.

- **Where a path of your own works:** the unit `install-service` writes lets the service write only
  its own directories. In `/run/soundtouch-watchdog` every user can reach the socket, and `group`
  decides who may open it. In the state directory `/var/lib/soundtouch-watchdog` only root and the
  service's user reach it, whatever `group` says. **Not below `/tmp` or `/var/tmp`:** the service has
  a `/tmp` and a `/var/tmp` of its own, so the socket opens there, no warning is logged and no other
  program finds it. Anywhere else it cannot be opened, which is a warning in the log.
- **Who may ask:** root and the service's own user. To let another user ask, name a group in
  `group`, put that user and the service's user into it and restart the service.
- **A socket that cannot be opened is a warning in the log**, and the watching goes on: another
  file at the path (left alone), an unknown group, or a group the service's user is not in. `serve`
  tries again after every pass, warns again only when the reason is another one, and logs one line
  when the socket opens. Only a look-up of `group` that never answers, from a directory service that
  hangs, stops `serve` with exit code 70.
- `self-check` shows where the socket is configured to be, or that it is off. It does not look whether it
  is open, and never counts it as a problem.
- **Who may ask may also change** the settings of the next section, `"never"` for the alerts included. With
  `change_settings = false` a caller still sees them and changes nothing.

---

## Changing settings without a file

Some settings can be changed while `serve` runs, by a program on the status socket or by hand:

| Setting                                                   | What it takes                                                                                             |
|-----------------------------------------------------------|-----------------------------------------------------------------------------------------------------------|
| `messages.email.<message>`, `messages.ntfy.<message>`     | the level of that message: `always`, `on_error` or `never`                                                |
| `messages.email.muted_kinds`, `messages.ntfy.muted_kinds` | alert kinds, separated by commas; `""` for none                                                           |
| `messages.updates`                                        | the level for your own update script                                                                      |
| `messages.language`                                       | the language of every message, by email and by ntfy alike: `en`, `de`, `es`, `fr`, `it` or `ru`           |
| `wifi.report_at`                                          | the time of the daily Wi-Fi report, `HH:MM`, in `[watchdog.alerts] timezone`, else in the host's own zone |

Run the commands as the user `serve` runs as, once `serve` has made its state file (before that they stop
with exit code 78):

```bash
sudo -u soundtouch-watchdog soundtouch-watchdog settings list
sudo -u soundtouch-watchdog soundtouch-watchdog settings set messages.email.start always
sudo -u soundtouch-watchdog soundtouch-watchdog settings reset messages.email.start
```

- A change wins over the configuration files, the environment and `--set` until it is reset, even when it is the
  value they give. `serve` takes it up before its next pass, so without a restart and at most one pass late.
- The changes are in `settings.json` beside the state file. `config` does not show them; `settings list`
  does, and `self-check` has a line `changed settings:` while there are any. `self-check` judges what `serve`
  runs on, the files with the changes; what only a change causes, a repair that pauses or every message at
  `never`, it shows and does not count as a problem.
- Recipients, the mail server, passwords and the repairs can only be changed in the files.
- An entry this version does not know, or whose value the configuration refuses, is left out with a warning
  in the log and stays in the file. A damaged file is moved aside as `settings.json.corrupt-<epoch seconds>`,
  the configuration holds for every setting not changed since, and the notice goes where `corrupt_state` is
  on. A file a newer version wrote is neither read nor changed.
- **A repair pauses** while a changed level or a changed `muted_kinds` leaves no one notifier with both its
  alert and the repair reports; `short` pauses with `account-short`, and the `repair` command makes no paused
  preset repair either. In the files the same is refused at the start instead. The clock repair needs no
  alert: it never pauses and is never refused for this.
- `change_settings = false` binds the socket alone: the commands work either way, and changes made before
  stay in force until they are reset.

---

## Customization Best Practices

**Do NOT modify deployed configuration files directly.** `config-deploy --force` replaces them
(keeping the old file as `<name>.bak`).

Instead, create your own override file in the layer's `config.d/` directory using a high-numbered
prefix (a file beside `config.toml` instead of in `config.d/` is not read at all):

```bash
# User-level customization (Linux)
~/.config/soundtouch-watchdog/config.d/999-myconfig.toml

# System-wide customization (Linux)
/etc/xdg/soundtouch-watchdog/config.d/999-myconfig.toml

# Host-specific customization (Linux)
/etc/xdg/soundtouch-watchdog/hosts/{hostname}.d/999-myconfig.toml
```

A file placed directly next to `config.toml` (outside `config.d/`) is never read: each layer reads
only `config.toml` plus its `config.d/` files.

**Why this works:**
- Files in each layer's `config.d/` directory are loaded in lexical order after `config.toml`
- Higher-numbered files (e.g., `999-`) load last and override earlier values, including the
  deployed `40-`, `50-`, `60-` and `90-` files
- `config-deploy` never writes a `999-myconfig.toml`, so a redeploy leaves your file alone

**Example `999-myconfig.toml`:**

```toml
# My custom overrides - survives a redeploy

[lib_log_rich]
console_level = "DEBUG"

[email]
smtp_hosts = ["smtp.mycompany.com:587"]
```

This approach keeps your customizations separate and safe from updates while still benefiting from new default values added in future versions.

---

## Library Use

Reading the configuration from Python is described in [docs/library.md](docs/library.md).
