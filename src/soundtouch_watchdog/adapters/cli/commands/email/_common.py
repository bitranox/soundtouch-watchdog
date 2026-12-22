"""Shared utilities for email CLI commands.

Contains configuration loading, error handling, and option decorators
shared between send-email and send-notification commands.
"""

from __future__ import annotations

import functools
import logging
import os
from typing import TYPE_CHECKING, Any, NoReturn

from btx_lib_mail import AttachmentSecurityError, SecretSafeModel
from pydantic import ConfigDict, SecretStr, ValidationError

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.email.config import describe_validation_error
from soundtouch_watchdog.adapters.email.sender import EmailConfig
from soundtouch_watchdog.domain.errors import ConfigurationError, DeliveryError
from soundtouch_watchdog.domain.text import exception_text, scrubbed_traceback

from ... import safe_console
from ...exit_codes import ExitCode
from ...typed_click import get_current_context, option

if TYPE_CHECKING:
    from collections.abc import Callable

    import rich_click as click
    from lib_layered_config import Config

    from soundtouch_watchdog.application.ports import LoadEmailConfigFromDict

logger = logging.getLogger(__name__)


class EmailConfigOverrides(SecretSafeModel):
    """The EmailConfig fields the command line overrides; ``None`` means the option was not given.

    Each field carries EmailConfig's own name, so a field EmailConfig renames is refused here
    instead of being passed along unnoticed. The password stays a ``SecretStr`` from the moment
    the command line hands it over, and a validation error never carries its value, not even in
    ``errors()`` or ``json()``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    credential_fields = frozenset({"smtp_password"})

    smtphosts: tuple[str, ...] | None = None
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_use_starttls: bool | None = None
    smtp_timeout: float | None = None
    raise_on_missing_attachments: bool | None = None
    raise_on_invalid_recipient: bool | None = None


def _hosts_or_none(_ctx: click.Context, _param: click.Parameter, value: tuple[str, ...]) -> tuple[str, ...] | None:
    """``--smtp-host`` as an override: Click hands an option given no time as ``()``, which overrides nothing.

    Args:
        _ctx: The command's click context (unused).
        _param: The option (unused).
        value: Every ``--smtp-host`` given, in order.

    Returns:
        The hosts, or None when none was given.

    Examples:
        >>> _hosts_or_none(None, None, ())
        >>> _hosts_or_none(None, None, ("smtp.example.com:587",))
        ('smtp.example.com:587',)
    """
    return value or None


def _secret_or_none(_ctx: click.Context, _param: click.Parameter, value: str | None) -> SecretStr | None:
    """``--smtp-password`` as a ``SecretStr`` from the moment Click hands it over, so it never renders.

    Args:
        _ctx: The command's click context (unused).
        _param: The option (unused).
        value: The password given, or None.

    Returns:
        The password as a ``SecretStr``, or None when none was given.

    Examples:
        >>> _secret_or_none(None, None, "pw")
        SecretStr('**********')
    """
    return None if value is None else SecretStr(value)


def apply_validated_overrides(base_config: EmailConfig, overrides: EmailConfigOverrides) -> EmailConfig:
    """Apply overrides with full Pydantic validation.

    Uses model_validate() with a merged mapping instead of model_copy(update=...)
    to ensure EmailConfig's validators run on all overridden values.

    Args:
        base_config: Base EmailConfig to merge overrides into.
        overrides: The options given on the command line.

    Returns:
        ``base_config`` itself when no option was given, else a new EmailConfig with the
        overrides applied and validated.

    Raises:
        ValidationError: When overrides contain invalid values.
    """
    given = overrides.model_dump(exclude_none=True)
    if not given:
        return base_config
    # An unset credential dumps as None, and a text field refuses None as an unquoted null.
    base_dict = {
        key: value
        for key, value in base_config.model_dump().items()
        if not (key in {"smtp_username", "smtp_password"} and value is None)
    }
    return EmailConfig.model_validate({**base_dict, **given})


def smtp_config_options(func: Callable[..., Any]) -> Callable[..., Any]:
    """Apply shared SMTP configuration override options to a Click command.

    Adds CLI flags for the SMTP connection and delivery settings (hosts, credentials,
    STARTTLS, timeout, ``raise_on_invalid_recipient``), each handed to the command under its
    :class:`EmailConfigOverrides` field name and type. ``send-email`` adds its own
    ``--raise-on-missing-attachments`` switch, since only it takes attachments.
    ``starttls_verify``, ``local_hostname``, ``delivery_deadline``, ``recipient_max_count``
    and the attachment settings have no flag; set them with ``--set email.<key>=...``.
    """
    options = [
        option(
            "--smtp-host",
            "smtphosts",
            multiple=True,
            default=(),
            callback=_hosts_or_none,
            help="Override SMTP host (can specify multiple; format host:port)",
        ),
        option("--smtp-username", default=None, help="Override SMTP authentication username"),
        option("--smtp-password", default=None, callback=_secret_or_none, help="Override SMTP authentication password"),
        option("--use-starttls/--no-use-starttls", "smtp_use_starttls", default=None, help="Override STARTTLS setting"),
        option("--timeout", "smtp_timeout", type=float, default=None, help="Override socket timeout in seconds"),
        option(
            "--raise-on-invalid-recipient/--no-raise-on-invalid-recipient",
            default=None,
            help="Override invalid recipient handling",
        ),
    ]
    return functools.reduce(lambda f, opt: opt(f), reversed(options), func)


def load_and_validate_email_config(config: Config, loader: LoadEmailConfigFromDict) -> EmailConfig:
    """Extract and validate email config from the provided Config object.

    Args:
        config: Already-loaded layered configuration object.
        loader: Function to load EmailConfig from dict.

    Returns:
        EmailConfig with validated SMTP configuration.

    Raises:
        click.exceptions.Exit: When the ``[email]`` section is refused, in one ``Error:`` line
            naming each refused file key (:func:`describe_email_rejection`), or names no SMTP host
            (exit code 78 / CONFIG_ERROR). Raised through ``ctx.exit`` rather than a bare
            ``SystemExit``, which under ``standalone_mode=False`` (see ``adapters/cli/main.py``)
            reaches the catch-all ``except BaseException`` branch and prints as ``SystemExit: N``.
    """
    try:
        email_config = loader(config.as_dict())
    except ValidationError as exc:
        reason = describe_email_rejection(exc)
        logger.error("Invalid configuration", extra={"error": reason, "error_type": type(exc).__name__})
        safe_console.echo(f"Error: {reason}", err=True)
        get_current_context().exit(ExitCode.CONFIG_ERROR)

    if not email_config.smtphosts:
        logger.error("No SMTP hosts configured")
        safe_console.echo(
            "\nError: No SMTP hosts configured. Please configure email.smtp_hosts in your config file.", err=True
        )
        safe_console.echo(f"See: {__init__conf__.shell_command} config-deploy --target user", err=True)
        get_current_context().exit(ExitCode.CONFIG_ERROR)

    return email_config


def execute_with_email_error_handling(
    *,
    operation: Callable[[], bool],
    recipients: list[str] | None,
    message_type: str,
    catches_file_not_found: bool = False,
) -> None:
    """Execute an email operation with unified error handling.

    Args:
        operation: Zero-arg callable returning True on success.
        recipients: Recipients for logging context.
        message_type: "Email" or "Notification" for display messages.
        catches_file_not_found: When True, catches FileNotFoundError
            (needed for send-email with attachments).

    Raises:
        click.exceptions.Exit: On any error (unless DEVELOPMENT_MODE is set).
        Exception: Re-raised in development mode for debugging.

    Exception Priority Order:
        Exceptions are caught in specificity order (most specific first):

        1. ConfigurationError -> CONFIG_ERROR (78): Missing/invalid config, including no
           from_address or no recipients configured and none given on the command line
        2. ValueError -> INVALID_ARGUMENT (22): Invalid parameters or email format
        3. FileNotFoundError -> FILE_NOT_FOUND (2): Missing attachment (if enabled)
        4. AttachmentSecurityError -> ATTACHMENT_REFUSED (77): An attachment btx_lib_mail's
           security checks refuse (blocked extension or directory, symlink, size, ...)
        5. DeliveryError/RuntimeError -> SMTP_FAILURE (69): SMTP transport failures
        6. Exception (catch-all) -> GENERAL_ERROR (1): Unexpected errors with traceback

        This ordering ensures specific exceptions aren't caught by broader handlers.
        When adding new exception types, insert them before the catch-all Exception handler.

    Development Mode:
        Set the DEVELOPMENT_MODE environment variable to any truthy value to
        re-raise unexpected exceptions instead of catching them. This surfaces
        bugs with full tracebacks during development.
    """
    try:
        result = operation()
    except ConfigurationError as exc:
        _handle_send_error(
            exc,
            f"{message_type} configuration error",
            "Configuration error",
            exit_code=ExitCode.CONFIG_ERROR,
        )
    except ValueError as exc:
        _handle_send_error(
            exc,
            f"Invalid {message_type.lower()} parameters",
            f"Invalid {message_type.lower()} parameters",
            exit_code=ExitCode.INVALID_ARGUMENT,
        )
    except FileNotFoundError as exc:
        if not catches_file_not_found:
            raise
        _handle_send_error(
            exc,
            "Attachment file not found",
            "Attachment file not found",
            exit_code=ExitCode.FILE_NOT_FOUND,
        )
    except AttachmentSecurityError as exc:
        _refuse_attachment(exc)
    except (DeliveryError, RuntimeError) as exc:
        _handle_send_error(
            exc,
            "SMTP delivery failed",
            "Failed to send email",
            exit_code=ExitCode.SMTP_FAILURE,
        )
    except Exception as exc:
        # In development mode, re-raise to surface bugs with full traceback
        if os.environ.get("DEVELOPMENT_MODE"):
            raise
        _handle_send_error(
            exc,
            f"Unexpected error sending {message_type.lower()}",
            "Unexpected error",
            exit_code=ExitCode.GENERAL_ERROR,
            log_traceback=True,
        )
    else:
        # Outside the try on purpose: a failed send exits through click's Exit, which is a
        # RuntimeError, so inside the try the DeliveryError/RuntimeError branch would catch it
        # and report the same failure a second time as "SMTP delivery failed".
        _handle_send_result(result, recipients, message_type)


def describe_email_rejection(exc: ValidationError) -> str:
    """Say in one line why ``EmailConfig`` refused a value, naming each key as the config file spells it.

    The problems :func:`describe_validation_error` lists are joined by ``"; "``: a reader edits
    ``email.timeout`` or ``email.smtp_hosts``, never the field names ``smtp_timeout`` or
    ``smtphosts`` the model uses. No refused value is ever part of the line; it can be the
    SMTP password.

    Args:
        exc: What loading or overriding ``EmailConfig`` raised.

    Returns:
        ``email.<key>: <reason>`` for each problem, joined by ``"; "``.

    Examples:
        >>> from soundtouch_watchdog.adapters.email.config import load_email_config_from_dict
        >>> try:
        ...     load_email_config_from_dict({"email": {"timeout": -5, "smtp_hosts": ["bad host:x"]}})
        ... except ValidationError as exc:
        ...     describe_email_rejection(exc).count("; "), "email.timeout:" in describe_email_rejection(exc)
        (1, True)
    """
    return "; ".join(describe_validation_error(exc))


def handle_validation_error(exc: ValidationError) -> NoReturn:
    """Refuse an invalid command-line override in one ``Error:`` line.

    Args:
        exc: The validation error.

    The refusal is told in one line like a refused ``[email]`` section (:func:`describe_email_rejection`),
    not as pydantic's multi-line report with its type tags and documentation URL.

    Raises:
        click.exceptions.Exit: Always raised, with the INVALID_ARGUMENT exit code.
    """
    reason = describe_email_rejection(exc)
    logger.error("Invalid configuration", extra={"error": reason, "error_type": type(exc).__name__})
    safe_console.echo(f"\nError: Invalid option value - {reason}", err=True)
    get_current_context().exit(ExitCode.INVALID_ARGUMENT)


def _refuse_attachment(exc: AttachmentSecurityError) -> NoReturn:
    """Report an attachment btx_lib_mail refused on security grounds, then exit 77.

    The refusal is policy working as configured, not a crash, so no traceback is logged. The
    user sees the library's reason, which names the violation and the resolved path; it never
    carries a credential.

    Args:
        exc: The refusal btx_lib_mail raised.

    Raises:
        click.exceptions.Exit: Always raised, with the ATTACHMENT_REFUSED exit code.
    """
    logger.error(
        "Attachment refused by security policy",
        extra={"reason": exc.reason, "violation_type": exc.violation_type.value},
    )
    safe_console.echo(f"\nError: Attachment refused by security policy - {exc.reason}", err=True)
    get_current_context().exit(ExitCode.ATTACHMENT_REFUSED)


def _handle_send_result(result: bool, recipients: list[str] | None, message_type: str) -> None:
    """Handle the result of a send operation.

    Args:
        result: True if send succeeded.
        recipients: Email recipients, or None when config defaults were used.
        message_type: "Email" or "Notification" for display.

    Raises:
        click.exceptions.Exit: If the send failed.
    """
    if result:
        safe_console.echo(f"\n{message_type} sent successfully!")
        logger.info("%s sent via CLI", message_type, extra={"recipients": recipients})
    else:
        safe_console.echo(f"\n{message_type} sending failed.", err=True)
        get_current_context().exit(ExitCode.SMTP_FAILURE)


def _handle_send_error(
    exc: Exception,
    log_message: str,
    user_message: str,
    *,
    exit_code: ExitCode = ExitCode.GENERAL_ERROR,
    log_traceback: bool = False,
) -> None:
    """Handle errors during send operations.

    Args:
        exc: The exception that occurred.
        log_message: Message for the logger.
        user_message: Message prefix for user display.
        exit_code: Exit code to use (default: GENERAL_ERROR).
        log_traceback: Whether to log the traceback too, as the ``send_traceback`` field with
            every URL cut to its host (:func:`scrubbed_traceback`). Never as the record's
            ``exc_info``: lib_log_rich renders that on every sink, unscrubbed, so a cause quoting a
            URL with credentials would reach the console and the journal as written.

    Raises:
        click.exceptions.Exit: Always raised, with the given exit code. Commands exit through
            click's context, never a bare ``SystemExit``, which ``main()`` would print as
            ``SystemExit: N``.
    """
    extra: dict[str, object] = {"error": exception_text(exc), "error_type": type(exc).__name__}
    if log_traceback:
        extra["send_traceback"] = scrubbed_traceback(exc)
    logger.error(log_message, extra=extra)
    safe_console.echo(f"\nError: {user_message} - {exception_text(exc)}", err=True)
    get_current_context().exit(exit_code)


__all__ = [
    "EmailConfigOverrides",
    "apply_validated_overrides",
    "describe_email_rejection",
    "execute_with_email_error_handling",
    "handle_validation_error",
    "load_and_validate_email_config",
    "smtp_config_options",
]
