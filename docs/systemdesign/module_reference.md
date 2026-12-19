# Module Reference: Architecture & File Index

## Status

Describes the modules as they are in the source tree. Update it with every change that adds,
moves or removes a module, a CLI option or a public name.

---

## Related Files

### Domain Layer
- `src/soundtouch_watchdog/domain/enums.py`  -  Type-safe enums (OutputFormat, DeployTarget)
- `src/soundtouch_watchdog/domain/errors.py`  -  Domain exceptions (ConfigurationError, DeliveryError, InvalidRecipientError)
- `src/soundtouch_watchdog/domain/message_part.py`  -  `MessagePart`, the parts of a message each `[watchdog.messages.<notifier>]` switch turns off
- `src/soundtouch_watchdog/domain/mail_document.py`  -  `Document`, a message as structure (its summary counts and its blocks: notes, the hourly floor's held-back note, alerts, the first-pass summary, clock repairs); no markup
- `src/soundtouch_watchdog/domain/mail_text.py`  -  `render_text`, a `Document` as the plain-text body every notifier sends
- `src/soundtouch_watchdog/domain/text.py`  -  Reported text made safe for a line (`strip_control_characters`, `clip`, `without_url_secrets`, the exception text helpers) and `plural`, how a message counts things

### Application Layer
- `src/soundtouch_watchdog/application/ports.py`  -  Callable Protocol definitions for adapter functions
- `src/soundtouch_watchdog/application/mail_preview.py`  -  `sample_messages` and `worst_case`: one message of every kind from made-up data (alerts, recoveries, the first-pass summary, the watchdog's notes, clock repairs, the test message, the worst case), composed by the real composers; a `Sample` with no document raises `SampleWithoutDocumentError` rather than losing its page

### Adapters Layer
- `src/soundtouch_watchdog/adapters/config/loader.py`  -  Configuration loading with LRU caching
- `src/soundtouch_watchdog/adapters/config/deploy.py`  -  Configuration deployment
- `src/soundtouch_watchdog/adapters/config/display.py`  -  Configuration display (TOML/JSON output, redaction)
- `src/soundtouch_watchdog/adapters/config/not_sensitive.py`  -  `NOT_SENSITIVE_KEYS`, the settings whose names look secret to the redaction but hold none (pass timings, payload limits, scrub patterns); `app_config` builds every rebuilt `Config` with them
- `src/soundtouch_watchdog/adapters/config/overrides.py`  -  CLI `--set` override parsing and deep-merge
- `src/soundtouch_watchdog/adapters/config/provenance.py`  -  Rebuild a configuration with changed values, provenance kept
- `src/soundtouch_watchdog/adapters/config/text_fields.py`  -  Credential/name fields stay the text written: restore lossless `.env`/environment digits at load, refuse every other conversion
- `src/soundtouch_watchdog/adapters/email/config.py`  -  EmailConfig (a btx_lib_mail ConfMail), the `[email]` key mapping and `load_email_config_from_dict`
- `src/soundtouch_watchdog/adapters/email/transport.py`  -  `send_email` / `send_notification` over btx_lib_mail
- `src/soundtouch_watchdog/adapters/email/sender.py`  -  Re-exports of `config.py` and `transport.py`
- `src/soundtouch_watchdog/adapters/email/validation.py`  -  Email recipient validation
- `src/soundtouch_watchdog/adapters/notifiers/html_mail.py`  -  `render_html`, a `Document` as the HTML part of a mail (cards, badges, a 600 px column, no image or script); `MailFooter`
- `src/soundtouch_watchdog/adapters/logging/setup.py`  -  lib_log_rich initialization; copies only the `LOG_*` lines of a `.env` into the environment, never over a variable that is already set
- `src/soundtouch_watchdog/adapters/cli/`  -  CLI adapter package:
  - `__init__.py`  -  Public facade
  - `constants.py`  -  Shared constants
  - `safe_console.py`  -  Encode-safe terminal output with control characters stripped from each line; use `safe_console.echo` instead of `click.echo` (`echo_own_styling` only for the help the program colours itself)
  - `json_output.py`  -  `terminal_json`, the one JSON renderer for the terminal: pure ASCII, every non-ASCII, control and format character escaped
  - `exit_codes.py`  -  POSIX exit codes (ExitCode IntEnum)
  - `context.py`  -  Click context helpers
  - `config_load.py`  -  Configuration load for the CLI; records a load failure, `start_logging` falls back to lib_log_rich's defaults plus the shipped `scrub_patterns` when `[lib_log_rich]` is refused (and raises `LoggingUnavailableError` when a `LOG_*` variable refuses even those, so every command exits 78), `describe_rejection` names every refused key in one line joined by `; `, `require_config` refuses with exit 78
  - `root.py`  -  Root command group
  - `main.py`  -  Entry point
  - `typed_click.py`  -  Strictly typed wrappers for rich_click's `option`, `version_option` and `get_current_context`
  - `commands/info.py`  -  info and the hidden fail command
  - `commands/config.py`  -  config, config-deploy, config-generate-examples commands
  - `commands/email/`  -  Email commands package:
    - `_common.py`  -  Shared SMTP override options and their typed `EmailConfigOverrides`, config
      loading and error-to-exit-code mapping
    - `send_email.py`  -  send-email command
    - `send_notification.py`  -  send-notification command
  - `commands/check.py`, `serve.py`, `accept.py`, `alert_trial.py` (test-alert), `mail_preview.py`
    (mail-preview), `self_check.py`, `install_service.py`  -  the watchdog's own commands

### Adapters Layer (In-Memory / Testing)
- `src/soundtouch_watchdog/adapters/memory/__init__.py`  -  Public facade + Protocol conformance assertions
- `src/soundtouch_watchdog/adapters/memory/clock.py`  -  In-memory clock setter and command runner (clock repair)
- `src/soundtouch_watchdog/adapters/memory/config.py`  -  In-memory config adapters
- `src/soundtouch_watchdog/adapters/memory/email.py`  -  In-memory email adapters
- `src/soundtouch_watchdog/adapters/memory/logging.py`  -  In-memory logging (a quiet lib_log_rich runtime for tests)

### Composition Layer
- `src/soundtouch_watchdog/composition/__init__.py`  -  Wires adapters to ports

### Entry Points
- `src/soundtouch_watchdog/entry.py`  -  Console-script entry point; wires production services before invoking the CLI
- `src/soundtouch_watchdog/__main__.py`  -  Thin shim for `python -m`
- `src/soundtouch_watchdog/__init__.py`  -  Public API exports
- `src/soundtouch_watchdog/__init__conf__.py`  -  Package metadata constants

### Configuration Defaults
- `src/soundtouch_watchdog/adapters/config/defaultconfig.toml`  -  Base defaults
- `src/soundtouch_watchdog/adapters/config/defaultconfig.d/40-layered-config.toml`  -  lib_layered_config integration docs
- `src/soundtouch_watchdog/adapters/config/defaultconfig.d/50-mail.toml`  -  Email defaults
- `src/soundtouch_watchdog/adapters/config/defaultconfig.d/90-logging.toml`  -  Logging defaults

### Tests
- `tests/conftest.py`  -  Shared fixtures (see Test Fixtures below)
- `tests/test_cache_effectiveness.py`  -  Configuration loading returns consistent (cached) results
- `tests/test_cli_attachment_refused.py`  -  An attachment btx_lib_mail's security checks refuse exits 77 with one `Error:` line, nothing delivered
- `tests/test_cli_config.py`  -  `config`, `config-deploy`, `config-generate-examples` commands
- `tests/test_cli_config_errors.py`  -  A configuration that cannot be loaded: who reports it, and who still runs
- `tests/test_cli_core.py`  -  Traceback, main entry, help, fail, info, unknown command
- `tests/test_cli_email.py`  -  `send-email`, `send-notification`, SMTP and credential overrides
- `tests/test_cli_email_config_errors.py`  -  An invalid `[email]` section or option value: one `Error:` line naming every problem, never pydantic's report
- `tests/test_cli_env_file.py`  -  `--env-file` path passing, validation and value override
- `tests/test_cli_exit_codes.py`  -  Exit codes through the CLI
- `tests/test_cli_main_exit.py`  -  Exit codes and stderr through the real `main()` entry point
- `tests/test_cli_overrides.py`  -  `--set` through the CLI
- `tests/test_cli_validation.py`  -  Profile name validation
- `tests/test_config_overrides.py`  -  `--set` parsing tests
- `tests/test_config_text_fields.py`  -  Text fields per layer: `.env`/environment digits restored, TOML/`--set` numbers and other conversions refused
- `tests/test_declared_dependencies.py`  -  Every third-party module imported at run time is a declared dependency
- `tests/test_deploy_mode_safety.py`  -  `--dir-mode`/`--file-mode` literal, range and safety checks
- `tests/test_deploy_permissions.py`  -  `config-deploy` permission options
- `tests/test_display.py`  -  Config display formatting tests
- `tests/test_email_attachment_lists.py`  -  A list-typed email setting in an unreadable form is refused, never dropped
- `tests/test_email_config_translation.py`  -  The `[email]` section becomes an EmailConfig: file keys kept, unknown keys refused
- `tests/test_email_password_secrecy.py`  -  The SMTP password never reaches an error message, the console or the log
- `tests/test_email_shipped_defaults.py`  -  The shipped `[email]` defaults keep the library's attachment protection on
- `tests/test_enums.py`  -  Domain enum tests
- `tests/test_errors.py`  -  Domain error types
- `tests/test_exception_text_sites.py`  -  Source scan: every exception rendered as text in `src/` goes through `domain/text.py`
- `tests/test_json_output.py`  -  `terminal_json` round-trips every control and format character class and leaves none raw
- `tests/test_logging.py`  -  Logging configuration model
- `tests/test_logging_dotenv_isolation.py`  -  Only `LOG_*` lines of a `.env` reach the environment; with `--env-file`, a refused `LOG_*` value in it stops every command with exit 78
- `tests/test_mail.py`  -  Email configuration and sending tests (the `integration` ones send real mail)
- `tests/test_memory_logging.py`  -  Testing-composition logging runtime and the per-test logging reset
- `tests/test_metadata.py`  -  Package metadata and PEP 561 marker tests
- `tests/test_metadata_sync.py`  -  `__init__conf__` constants stay in sync with `pyproject.toml`
- `tests/test_module_entry.py`  -  `python -m` entry tests
- `tests/test_module_reference_sync.py`  -  The EmailConfig field table in this document matches the model
- `tests/test_permission_defaults.py`  -  `config-deploy` hands permissions to lib_layered_config: `--set` overrides, `.env` and deployed destinations never decide a mode, refusals exit 78
- `tests/test_ports.py`  -  Protocol conformance tests
- `tests/test_property_email.py`  -  Property-based EmailConfig tests
- `tests/test_property_overrides.py`  -  Property-based `--set` override tests
- `tests/test_safe_console.py`  -  Legacy-codepage and control-character output tests, plus the guards forbidding direct `click.echo` and a JSON dump past `terminal_json`

---

## Architecture

### Layer Assignments

| Directory/Module       | Layer       | Responsibility                                                                                                        |
|------------------------|-------------|-----------------------------------------------------------------------------------------------------------------------|
| `domain/`              | Domain      | Pure logic - no I/O, logging, or frameworks, except reading a traceback's source lines through linecache for log text |
| `application/ports.py` | Application | Protocol definitions for adapters                                                                                     |
| `adapters/config/`     | Adapters    | Configuration loading, deployment, display                                                                            |
| `adapters/email/`      | Adapters    | SMTP email sending                                                                                                    |
| `adapters/logging/`    | Adapters    | lib_log_rich initialization                                                                                           |
| `adapters/cli/`        | Adapters    | Click CLI framework integration                                                                                       |
| `adapters/memory/`     | Adapters    | In-memory implementations for testing                                                                                 |
| `composition/`         | Composition | Wires adapters to ports                                                                                               |

### Import Enforcement

Layer boundaries enforced via `import-linter` contracts in `pyproject.toml`:
- **Domain is pure**: Cannot import from adapters or composition
- **Clean Architecture layers**: Validates dependency direction (composition -> adapters -> application -> domain)
- **The domain writes no markup**: the domain may not import the stdlib `html` module; only the email
  notifier's renderer writes HTML

Run `lint-imports` to verify compliance.

---

## Exit Codes

POSIX-conventional exit codes defined in `adapters/cli/exit_codes.py`:

| Code | Name                 | Usage                                                                                                                                                                                                    |
|------|----------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| 0    | `SUCCESS`            | Command completed successfully                                                                                                                                                                           |
| 1    | `GENERAL_ERROR`      | Unhandled exception, general failure                                                                                                                                                                     |
| 2    | `FILE_NOT_FOUND`     | Attachment or file not found; also click's usage error (bad option value, malformed `--set`, invalid `--profile` name)                                                                                   |
| 13   | `PERMISSION_DENIED`  | Cannot write to target directory                                                                                                                                                                         |
| 22   | `INVALID_ARGUMENT`   | Invalid CLI argument or section not found                                                                                                                                                                |
| 69   | `SMTP_FAILURE`       | SMTP delivery failed                                                                                                                                                                                     |
| 70   | `PAST_DEADLINE`      | A pass ran past its deadline (`serve`, or `accept` holding the state lock)                                                                                                                               |
| 75   | `TEMPORARY_FAILURE`  | `serve`'s start message reached no notifier, or the resolver could not answer for `repair.speaker_service_url` and nothing else is wrong (each command's own checks included); a later start may succeed |
| 77   | `ATTACHMENT_REFUSED` | Attachment refused by btx_lib_mail's security checks (blocked extension or directory, symlink, size, ...)                                                                                                |
| 78   | `CONFIG_ERROR`       | Configuration missing, not loadable or invalid                                                                                                                                                           |
| 110  | `TIMEOUT`            | Operation timed out                                                                                                                                                                                      |
| 130  | `SIGNAL_INT`         | Interrupted (SIGINT/Ctrl+C)                                                                                                                                                                              |
| 141  | `BROKEN_PIPE`        | Output pipe closed                                                                                                                                                                                       |
| 143  | `SIGNAL_TERM`        | Terminated (SIGTERM)                                                                                                                                                                                     |

---

## CLI Commands

### Root Command

**Command:** `soundtouch-watchdog`

| Option                         | Description                                 |
|--------------------------------|---------------------------------------------|
| `--version`                    | Show version and exit                       |
| `--traceback / --no-traceback` | Show full Python traceback on errors        |
| `--profile NAME`               | Load configuration from a named profile     |
| `--set SECTION.KEY=VALUE`      | Override configuration setting (repeatable) |
| `--env-file PATH`              | Explicit `.env` file path                   |
| `-h, --help`                   | Show help and exit                          |

Every command also exits 2 for a malformed or conflicting `--set` or an invalid `--profile`
name, and 78 when a `LOG_*` variable is refused (logging cannot start).

### info

Print resolved package metadata.

**Exit codes:** 0

### fail

Trigger intentional `RuntimeError` for testing error handling.

**Exit codes:** 1

### config

Display merged configuration from all sources.

| Option                   | Description                    |
|--------------------------|--------------------------------|
| `--format [human\|json]` | Output format (default: human) |
| `--section NAME`         | Show only specific section     |
| `--profile NAME`         | Override the root's profile    |

**Exit codes:** 0, 2 (usage error), 22 (section not found), 78 (configuration not loadable)

### config-deploy

Deploy default configuration to system or user directories.

| Option                             | Description                                                      |
|------------------------------------|------------------------------------------------------------------|
| `--target [app\|host\|user]`       | Target layer(s)  -  required, repeatable                         |
| `--force`                          | Replace differing files, keeping the old one as `<name>.bak`     |
| `--profile NAME`                   | Deploy to profile subdirectory                                   |
| `--permissions / --no-permissions` | Set Unix permissions (default: `enabled` from the configuration) |
| `--dir-mode MODE`                  | Directory mode for every target (octal)                          |
| `--file-mode MODE`                 | File mode for every target (octal)                               |

The command reads no permission setting itself: lib_layered_config reads
`[lib_layered_config.default_permissions]` (never from `.env`) and takes any `--set` of it.

**Exit codes:** 0, 1, 2 (usage error, including a refused `--dir-mode`/`--file-mode` or `--profile` name, `--no-permissions` together with a mode, and a malformed or conflicting `--set`), 13 (permission denied), 78 (lib_layered_config refused the permission settings: a configured one, which both `--dir-mode` and `--file-mode` or `--no-permissions` deploy past, or a `--set` of `lib_layered_config.default_permissions`)

### config-generate-examples

Generate example configuration files.

| Option              | Description                   |
|---------------------|-------------------------------|
| `--destination DIR` | Target directory  -  required |
| `--force`           | Overwrite existing files      |

**Exit codes:** 0, 1

### send-email

Send email using configured SMTP settings.

| Option                                                               | Description                          |
|----------------------------------------------------------------------|--------------------------------------|
| `--to ADDRESS`                                                       | Recipient (repeatable)               |
| `--subject TEXT`                                                     | Subject line  -  required            |
| `--body TEXT`                                                        | Plain-text body                      |
| `--body-html TEXT`                                                   | HTML body                            |
| `--from ADDRESS`                                                     | Override sender                      |
| `--attachment PATH`                                                  | File to attach (repeatable)          |
| `--smtp-host HOST:PORT`                                              | Override SMTP host (repeatable)      |
| `--smtp-username USER`                                               | Override username                    |
| `--smtp-password PASS`                                               | Override password                    |
| `--use-starttls / --no-use-starttls`                                 | Override STARTTLS                    |
| `--timeout SECONDS`                                                  | Override timeout                     |
| `--raise-on-missing-attachments / --no-raise-on-missing-attachments` | Override missing-attachment handling |
| `--raise-on-invalid-recipient / --no-raise-on-invalid-recipient`     | Override invalid-recipient handling  |

**Exit codes:** 0, 2 (file not found, or usage error), 22 (invalid option value), 69 (SMTP failure), 77 (an attachment refused by btx_lib_mail's security checks), 78 (configuration: a refused `[email]` section, no SMTP hosts, no sender or recipients configured and none given, or configuration not loadable)

### send-notification

Send simple plain-text notification email.

| Option                                                           | Description                         |
|------------------------------------------------------------------|-------------------------------------|
| `--to ADDRESS`                                                   | Recipient (repeatable)              |
| `--subject TEXT`                                                 | Subject  -  required                |
| `--message TEXT`                                                 | Message  -  required                |
| `--from ADDRESS`                                                 | Override sender                     |
| `--smtp-host HOST:PORT`                                          | Override SMTP host (repeatable)     |
| `--smtp-username USER`                                           | Override username                   |
| `--smtp-password PASS`                                           | Override password                   |
| `--use-starttls / --no-use-starttls`                             | Override STARTTLS                   |
| `--timeout SECONDS`                                              | Override timeout                    |
| `--raise-on-invalid-recipient / --no-raise-on-invalid-recipient` | Override invalid-recipient handling |

**Exit codes:** 0, 2 (usage error), 22 (invalid option value), 69 (SMTP failure), 78 (configuration: a refused `[email]` section, no SMTP hosts, no recipients configured and none given, or configuration not loadable)

### Watchdog commands

The watchdog's own commands; `<command> --help` lists their options, and the README's command table
says what each is for.

| Command           | Purpose                                                                                              |
|-------------------|------------------------------------------------------------------------------------------------------|
| `check`           | Read the service and every speaker once and report what is wrong; read-only                          |
| `serve`           | Watch the site until stopped: a pass every site interval, the streams daily, alerts as they fall due |
| `accept`          | Make the current state the last-known-good after a deliberate change                                 |
| `test-alert`      | Send one labelled test message through each configured notifier                                      |
| `mail-preview`    | Write every kind of mail as an HTML page, or mail the worst case to the configured recipients        |
| `self-check`      | Check that this user and configuration can run `serve`, and summarise the state                      |
| `install-service` | Install `serve` as a systemd service and verify it as the user it runs as (Linux)                    |

**Exit codes of `check`:** 0 fine, 1 findings, 2 could not tell, 75 try again later (the resolver could not answer for `repair.speaker_service_url` and nothing else is wrong), 78 configuration error

---

## Profile Validation

Profile names (`--profile` option) are validated using `lib_layered_config.validate_profile_name()`.

### validate_profile()

**Location:** `adapters/config/loader.py`

```python
def validate_profile(profile: str, max_length: int | None = None) -> None:
    """Validate profile name using lib_layered_config."""
```

| Parameter    | Type          | Default  | Description                                 |
|--------------|---------------|----------|---------------------------------------------|
| `profile`    | `str`         | required | Profile name to validate                    |
| `max_length` | `int \| None` | 64       | Maximum length (DEFAULT_MAX_PROFILE_LENGTH) |

### Validation Rules

| Rule             | Description                                          |
|------------------|------------------------------------------------------|
| Maximum length   | 64 characters (configurable via `max_length`)        |
| Character set    | ASCII alphanumeric, hyphens (`-`), underscores (`_`) |
| Start character  | Must start with alphanumeric character               |
| Empty string     | Rejected                                             |
| Windows reserved | CON, PRN, AUX, NUL, COM1-9, LPT1-9 rejected          |
| Path traversal   | `/`, `\`, `..` rejected                              |
| Control chars    | Rejected                                             |

### Error Handling

Raises `ValueError` with descriptive message on invalid input.

---

## Email Configuration

### EmailConfig Fields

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

### Attachment Security Fields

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

### Configuration Loading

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

A refused section is reported as one `Error:` line naming every problem as
`email.<file key>: <reason>`, joined by `; ` (`describe_rejection` in `adapters/cli/config_load.py`),
never with the refused value.

`adapters/email/config.py` also exports the key tables the loader works from:

| Name                | Content                                                                      |
|---------------------|------------------------------------------------------------------------------|
| `SECTION_KEYS`      | Every key `[email]` accepts (the `attachments` table included)               |
| `ATTACHMENT_KEYS`   | Every key `[email.attachments]` accepts; each names field `attachment_<key>` |
| `FILE_KEY_TO_FIELD` | File key -> `EmailConfig` field, for the six keys whose names differ         |

---

## Configuration Overrides

`adapters/config/overrides.py` parses and applies `--set SECTION.KEY=VALUE`. Public names
(`__all__`):

| Name              | Kind     | Purpose                                                                                 |
|-------------------|----------|-----------------------------------------------------------------------------------------|
| `parse_override`  | function | Split one `SECTION.KEY[.SUBKEY...]=VALUE` string into a `ConfigOverride`                |
| `coerce_value`    | function | Read a raw value as JSON (bool, number, null, array, object), falling back to the text  |
| `nest_overrides`  | function | Parse all `--set` values into the nested mapping they override, refusing contradictions |
| `apply_overrides` | function | Deep-merge the overrides into a `Config`, recording their provenance as `CLI_LAYER`     |
| `ConfigOverride`  | class    | One parsed override: section, key path and value                                        |
| `CoercedValue`    | type     | Union of the types `coerce_value` can return                                            |
| `CLI_LAYER`       | constant | Provenance layer name (`"cli"`) for a value that came from `--set`                      |

---

## Testing Infrastructure

### In-Memory Adapters

The `adapters/memory/` package provides lightweight implementations for testing:

| Module              | Protocols Satisfied                                                         |
|---------------------|-----------------------------------------------------------------------------|
| `memory/clock.py`   | `ClockSetter`, `TimedCommandRunner`                                         |
| `memory/config.py`  | `GetConfig`, `GetDefaultConfigPath`, `DeployConfiguration`, `DisplayConfig` |
| `memory/email.py`   | `SendEmail`, `SendNotification`                                             |
| `memory/logging.py` | `InitLogging`                                                               |

`adapters/memory` exports `EmailSpy` (from `memory/email.py`): its `send_email` and
`send_notification` methods satisfy the email ports and record each call as a `CapturedEmail` /
`CapturedNotification` in `sent_emails` / `sent_notifications`; `should_fail` makes them return
False and `raise_exception` makes them raise. Create one spy per test.

Use `composition.build_testing()` to wire all in-memory adapters. It wires the real
`load_email_config_from_dict`, so CLI tests run through the same translation as production.

### Test Fixtures (conftest.py)

| Fixture                   | Purpose                                                                                                                                                                 |
|---------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `config_factory`          | Creates real `Config` instances from test data                                                                                                                          |
| `inject_config`           | Injects config into CLI path                                                                                                                                            |
| `cli_runner`              | Fresh `CliRunner` per test                                                                                                                                              |
| `strip_ansi`              | Strips ANSI escape codes from output                                                                                                                                    |
| `clear_config_cache`      | Clears LRU cache before tests                                                                                                                                           |
| `managed_traceback_state` | Resets/restores traceback configuration                                                                                                                                 |
| `isolated_logging_state`  | Autouse: after every test, shuts the lib_log_rich runtime down and restores the root logger; yields that restore step                                                   |
| `user_layer_in_tmp_path`  | Points the user-layer location (`HOME`, `XDG_CONFIG_HOME`) at `tmp_path` and returns it, so a real deploy writes there |

---

**Last Updated:** 2026-10-12 (EmailConfig as a btx_lib_mail ConfMail, `send-notification` options, test fixtures)
