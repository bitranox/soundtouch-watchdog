# Python API

`soundtouch-watchdog` is a program first. What it offers for import is small: read its
configuration, and send mail through its mail settings. How to add it to a project is in
[INSTALL.md](../INSTALL.md#use-as-a-library).

A program that wants to know how a site is doing, or to change a setting while `serve` runs, talks
to the running watchdog over its [status socket](protocol.md) instead of importing it.

## `soundtouch_watchdog`

### `get_config(*, profile=None, start_dir=None, dotenv_path=None) -> Config`

Reads every configuration layer and returns the merged result as a `lib_layered_config` `Config`,
which also knows where each value came from.

| Argument      | Meaning                                                                           |
|---------------|-----------------------------------------------------------------------------------|
| `profile`     | the name of a profile, or `None`                                                  |
| `start_dir`   | where the upward search for a `.env` file starts; `None` is the current directory |
| `dotenv_path` | an explicit `.env` file; no search then                                           |

The result is cached: a second call with the same arguments returns the same object without reading
the files again. An invalid profile name raises `ValueError`; a file that cannot be read or parsed
raises a `lib_layered_config` `ConfigError`.

```python
from soundtouch_watchdog import get_config

config = get_config()
print(config.get("watchdog.service_url") or "not set")

log_config = config.get("lib_log_rich", default={})
email_config = config.get("email", default={})
print(sorted(config.as_dict()))
```

### `print_info() -> None`

Prints the name, version, homepage and command name to stdout, like `soundtouch-watchdog info`.

```python
from soundtouch_watchdog import print_info

print_info()
```

## Sending mail

`soundtouch_watchdog.composition` exports two functions for it, `send_email` and
`send_notification`. Every argument is passed by name.

```python
send_email(*, config, recipients=None, subject, body="", body_html="",
           from_address=None, attachments=None, transport=None) -> bool
send_notification(*, config, recipients=None, subject, message,
                  from_address=None, transport=None) -> bool
```

| Argument       | Meaning                                                            |
|----------------|--------------------------------------------------------------------|
| `config`       | an `EmailConfig`: servers, login and defaults                      |
| `recipients`   | one address or a sequence; `None` uses those of `config`           |
| `subject`      | the subject                                                        |
| `body`         | the plain text (`message` in `send_notification`)                  |
| `body_html`    | the HTML version, sent together with the plain text                |
| `from_address` | the sender; `None` uses that of `config`                           |
| `attachments`  | a sequence of `Path`                                               |
| `transport`    | what delivers the mail; `None` is SMTP. A test passes its own here |

They return `True` when the mail was delivered and `False` when the transport reports a partial
failure without raising. They raise:

| Exception                 | When                                                                           |
|---------------------------|--------------------------------------------------------------------------------|
| `ConfigurationError`      | no server, no sender or no recipient                                           |
| `InvalidRecipientError`   | a recipient is not a valid address (a `ValueError`)                            |
| `ValueError`              | more recipients or attachments than the configured limits                      |
| `FileNotFoundError`       | an attachment is missing or unreadable, with `raise_on_missing_attachments` on |
| `AttachmentSecurityError` | an attachment was refused by the security checks                               |
| `DeliveryError`           | every server failed for a recipient                                            |

```python
from pydantic import SecretStr

from soundtouch_watchdog.adapters.email.sender import EmailConfig
from soundtouch_watchdog.composition import send_email, send_notification

# Configure email. EmailConfig is a btx_lib_mail ConfMail, so in Python the fields use the
# library's names (smtphosts, smtp_use_starttls, smtp_timeout, smtp_starttls_verify,
# smtp_local_hostname, smtp_delivery_deadline); configuration files keep their keys (smtp_hosts,
# use_starttls, timeout, starttls_verify, local_hostname, delivery_deadline). smtp_password is a
# SecretStr: it prints as '**********' in logs, reprs and dumps, and
# config.smtp_password.get_secret_value() returns the plain text.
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

`load_email_config_from_dict(config.as_dict())`, also exported by `soundtouch_watchdog.composition`,
turns the `[email]` section of the configuration into an `EmailConfig`. The fields and their file
keys are in [CONFIG.md](../CONFIG.md#fields).
