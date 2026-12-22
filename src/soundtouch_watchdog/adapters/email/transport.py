"""SMTP email transport functions.

Provides the send_email and send_notification functions that handle
SMTP communication via btx_lib_mail.
"""

from __future__ import annotations

import base64
import logging
import re
import smtplib
from typing import IO, TYPE_CHECKING

from btx_lib_mail.lib_mail import SmtplibTransport, Transport
from btx_lib_mail.lib_mail import send as btx_send

from soundtouch_watchdog.domain.errors import ConfigurationError, DeliveryError
from soundtouch_watchdog.domain.text import clip, exception_text, scrubbed_traceback, strip_control_characters

from .validation import validate_recipients

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from btx_lib_mail.lib_mail import DeliveryOptions

    from .config import EmailConfig

logger = logging.getLogger(__name__)

#: The most characters of one host's failure kept in a DeliveryError: a server reply is text from
#: a network peer, so it is bounded before it joins the message.
_FAILURE_TEXT_LIMIT = 200


def _credential_forms(credentials: tuple[str, str] | None) -> tuple[str, ...]:
    """Every form in which smtplib sends ``credentials`` that contains the password.

    AUTH PLAIN sends base64 of ``"\\0user\\0password"``, AUTH LOGIN base64 of the password on its
    own; CRAM-MD5 sends only a digest. A server that quotes the exchange back quotes one of these.

    Args:
        credentials: ``(username, password)``, or ``None`` when the send does not log in.

    Returns:
        The plain password and its two base64 forms; nothing when there is no password.

    Examples:
        >>> _credential_forms(("u", "pw"))
        ('AHUAcHc=', 'cHc=', 'pw')
        >>> _credential_forms(None)
        ()
    """
    if credentials is None or not credentials[1]:
        return ()
    username, password = credentials

    def b64(text: str) -> str:
        return base64.b64encode(text.encode("utf-8")).decode("ascii")

    return (b64(f"\0{username}\0{password}"), b64(password), password)


#: What may not follow any matched alternative: a word character or a hyphen, so a replaced token
#: never leaves a fragment of a longer word behind.
_NOT_FOLLOWED_BY_A_WORD = r"(?![\w-])"
#: What may not follow a bare login (one with no ``@``): the word boundary above, plus a dot and a
#: word character, so ``mail`` does not rewrite the host name ``mail.example.com`` it begins. A
#: full address already names its own host, so this stricter lookahead is never applied to one.
_NOT_FOLLOWED_BY_A_HOST_CONTINUATION = r"(?![\w-]|\.\w)"


class _SendAddresses:
    """The addresses one send names, found in a server's reply in any letter case.

    A server's reply may quote the recipient it refused, the sender or the login, and may do so
    in its own letter case. They are replaced by the part each plays before the reply is bounded,
    so a cut cannot leave part of one behind. Each is matched only as a whole token: a login such
    as ``mail`` must not eat the word inside ``mailbox``.

    Args:
        sender: The envelope sender.
        recipients: Every recipient of the send.
        username: The SMTP login, or ``None`` when the send does not log in.

    Examples:
        >>> addresses = _SendAddresses(sender="w@example.com", recipients=["o@example.com"], username="w")
        >>> addresses.replace("550 <O@EXAMPLE.COM> unknown; w@example.com as W; mailbox full")
        '550 <<recipient>> unknown; <sender> as <smtp username>; mailbox full'
        >>> addresses.replace("550 o@example.com.Retry later")
        '550 <recipient>.Retry later'
    """

    def __init__(self, *, sender: str, recipients: Sequence[str], username: str | None) -> None:
        named = [(sender, "<sender>"), *((recipient, "<recipient>") for recipient in recipients)]
        if username:
            named.append((username, "<smtp username>"))
        # Longest first, so a login that is the start of an address does not claim it.
        ordered = sorted(((text, role) for text, role in named if text), key=lambda pair: -len(pair[0]))
        self._roles = [role for _, role in ordered]
        # Each alternative keeps its own trailing lookahead: a bare login such as ``mail`` must
        # not rewrite the host name ``mail.example.com`` it begins, but a full address already
        # names its own host, so a dot and a word after it (unrelated trailing prose, such as
        # ``owner@example.com.Retry later``) must not keep the address from being replaced.
        alternatives = "|".join(
            f"({re.escape(text)}){_NOT_FOLLOWED_BY_A_WORD if '@' in text else _NOT_FOLLOWED_BY_A_HOST_CONTINUATION}"
            for text, _ in ordered
        )
        # Not preceded by a word character, a hyphen or a dot.
        self._pattern = re.compile(rf"(?<![\w.+-])(?:{alternatives})", re.IGNORECASE) if ordered else None

    def replace(self, text: str) -> str:
        """``text`` with every address of the send replaced by the part it plays."""
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda match: self._roles[(match.lastindex or 1) - 1], text)


def _describe_failure(exc: Exception, *, secrets: tuple[str, ...] = (), addresses: _SendAddresses | None = None) -> str:
    """Say why one host refused, in one bounded line with the credential's known forms removed.

    Only two kinds of exception contribute their text: an SMTP error (its text is the server's
    reply or smtplib's own fixed wording) and an OSError (the socket's errno text). Anything else
    is named by type alone, because its text is not known to be credential-free: smtplib encodes
    the AUTH string to ASCII, and a UnicodeEncodeError quotes the string it failed on.
    btx_lib_mail sends a non-ASCII credential with UTF-8 AUTH PLAIN instead; this keeps such text
    out of the error should one arise another way. A server's reply is text the server chose, so
    each of ``secrets`` (the forms smtplib sent, see :func:`_credential_forms`) is replaced before
    the reply is kept, also when quoted unpadded, wrapped or cut short (:func:`_redact_secret`);
    a server that transformed the credential some other way (decoded it, re-encoded it) is not
    caught.

    Args:
        exc: What the transport raised for one host.
        secrets: Text to remove from the reply, longest forms first.
        addresses: The send's addresses, replaced in the reply before it is bounded.

    Returns:
        One bounded line with no control characters, such as
        ``SMTPAuthenticationError: 535 Authentication credentials invalid``.

    Examples:
        >>> _describe_failure(smtplib.SMTPAuthenticationError(535, b"5.7.8 Bad\\r\\ncredentials"))
        'SMTPAuthenticationError: 535 5.7.8 Bad credentials'
        >>> _describe_failure(smtplib.SMTPAuthenticationError(535, b"bad cHc="), secrets=("cHc=",))
        'SMTPAuthenticationError: 535 bad [redacted]'
        >>> _describe_failure(UnicodeEncodeError("ascii", "x", 0, 1, "ordinal not in range(128)"))
        'UnicodeEncodeError'
    """
    name = type(exc).__name__
    if isinstance(exc, smtplib.SMTPResponseException):
        reply = exc.smtp_error.decode("utf-8", "replace") if isinstance(exc.smtp_error, bytes) else exc.smtp_error
        detail = f"{exc.smtp_code} {reply}"
    elif isinstance(exc, (smtplib.SMTPException, OSError)):
        detail = exception_text(exc)
    else:
        return name
    # Fold and strip FIRST: an invisible character inside an echoed address (a soft hyphen, a
    # zero-width space) would otherwise hide it from the replacement, and the stripping after it
    # would join it back together. Each secret is folded and stripped the same way, so it still
    # matches the folded reply.
    detail = _one_clean_line(detail)
    for secret in (cleaned for cleaned in map(_one_clean_line, secrets) if cleaned):
        detail = _redact_secret(detail, secret)
    if addresses is not None:
        detail = addresses.replace(detail)
    return clip(f"{name}: {detail}", _FAILURE_TEXT_LIMIT)


#: How much of a secret's start a reply must quote to be redacted, when the secret is longer: eight
#: base64 characters carry six bytes, and a server that cuts its echo short still leaks those.
_MIN_REDACTED_PREFIX = 8


def _redact_secret(text: str, secret: str) -> str:
    """``text`` with every quotation of ``secret`` replaced by ``[redacted]``, reshaped ones too.

    A server need not quote what smtplib sent byte for byte: it may drop base64 padding, wrap a
    long line (folded to a space before this runs), or cut the echo short. So a quotation is the
    secret's first ``_MIN_REDACTED_PREFIX`` characters (all of it when shorter), whitespace allowed
    between characters, extended as far as the text keeps following the secret, plus any padding.
    Redacting a little too much is the safe direction here.

    Args:
        text: One folded line of a server's reply.
        secret: One form of the credential (see :func:`_credential_forms`).

    Returns:
        ``text`` with each quotation replaced.

    Examples:
        >>> _redact_secret("bad cHc= x", "cHc=")
        'bad [redacted] x'
        >>> _redact_secret("bad UFctU0VO VElORUw x", "UFctU0VOVElORUwtNDcxMQ==")
        'bad [redacted] x'
    """
    core = secret.rstrip("=") or secret
    head = re.compile(r"\s*".join(map(re.escape, core[:_MIN_REDACTED_PREFIX])))
    kept: list[str] = []
    position = 0
    while (match := head.search(text, position)) is not None:
        end = _follow(text, match.end(), core[_MIN_REDACTED_PREFIX:])
        kept += [text[position : match.start()], "[redacted]"]
        position = _past_padding(text, end)
    return "".join(kept) + text[position:]


def _follow(text: str, start: int, rest: str) -> int:
    """Where a quotation that has matched up to ``start`` ends, extending it through ``rest``."""
    end = start
    for expected in rest:
        candidate = _skip_whitespace(text, end)
        if candidate >= len(text) or text[candidate] != expected:
            break
        end = candidate + 1
    return end


def _past_padding(text: str, end: int) -> int:
    """``end`` moved past base64 padding that follows it, whitespace allowed before the padding."""
    candidate = _skip_whitespace(text, end)
    if candidate >= len(text) or text[candidate] != "=":
        return end
    while candidate < len(text) and text[candidate] == "=":
        candidate += 1
    return candidate


def _skip_whitespace(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _one_clean_line(text: str) -> str:
    # Fold a multi-line reply onto one line before stripping, so its lines stay apart as words.
    return strip_control_characters(" ".join(text.split()))


class _FailureRecordingTransport:
    """Transport that delegates delivery and remembers why each host refused.

    btx_lib_mail logs a host's failure and then raises a RuntimeError naming only the recipients
    and hosts, so the reason (an SMTP server's "535 Authentication credentials invalid") never
    reaches the caller. Wrapping the transport seam is the one place that still sees it.

    Reasons are kept per recipient and host: one host can refuse two recipients for different
    reasons, and a recipient a later host took must not lend its earlier refusal to the recipients
    btx_lib_mail names as failed.
    """

    def __init__(self, inner: Transport, *, addresses: _SendAddresses) -> None:
        self._inner = inner
        self._addresses = addresses
        self.failures: dict[tuple[str, str], str] = {}

    def deliver(
        self,
        *,
        host: str,
        sender: str,
        recipient: str,
        message: IO[bytes],
        delivery: DeliveryOptions,
    ) -> None:
        """Deliver through the wrapped transport; record the reason when ``host`` refuses.

        A delivery that succeeds drops the recipient's earlier refusals, so only recipients no
        host took are explained.
        """
        try:
            self._inner.deliver(host=host, sender=sender, recipient=recipient, message=message, delivery=delivery)
        except Exception as exc:
            self.failures[recipient, host] = _describe_failure(
                exc, secrets=_credential_forms(delivery.credentials), addresses=self._addresses
            )
            raise
        self.failures = {key: reason for key, reason in self.failures.items() if key[0] != recipient}

    def host_reasons(self) -> tuple[str, ...]:
        """Each host's distinct reasons, naming no address of the send, in the order they were met."""
        return tuple(dict.fromkeys(f"{host}: {reason}" for (_, host), reason in self.failures.items()))

    def explain(self, summary: str) -> str:
        """Append each failed recipient's reason at each host to btx_lib_mail's ``summary`` line."""
        if not self.failures:
            return summary
        reasons = "; ".join(f"{recipient} via {host}: {reason}" for (recipient, host), reason in self.failures.items())
        return f"{summary} ({reasons})"


def _resolve_sender(config: EmailConfig, from_address: str | None) -> str:
    """Determine the sender address from override or config default.

    Args:
        config: Email configuration with optional default from_address.
        from_address: Explicit override, or None to use config default.

    Returns:
        Resolved sender address.

    Raises:
        ConfigurationError: When neither override nor config provides a from_address.
    """
    sender = from_address if from_address is not None else config.from_address
    if sender is None:
        raise ConfigurationError("No from_address configured and no override provided")
    return sender


def _resolve_recipients(
    config: EmailConfig,
    recipients: str | Sequence[str] | None,
) -> list[str]:
    """Normalize recipients from override or config default.

    Args:
        config: Email configuration with optional default recipients.
        recipients: Single address, sequence of addresses, or None for config default.

    Returns:
        Non-empty list of recipient addresses.

    Raises:
        ConfigurationError: When no recipients are available from either source.
        InvalidRecipientError: When a runtime recipient has invalid email format.
    """
    if recipients is not None:
        recipient_list = [recipients] if isinstance(recipients, str) else list(recipients)
        # Validate runtime recipients (config recipients validated by Pydantic)
        validate_recipients(recipient_list)
    else:
        recipient_list = list(config.recipients)

    if not recipient_list:
        raise ConfigurationError("No recipients configured and no override provided")
    return recipient_list


def _validate_smtp_hosts(config: EmailConfig) -> None:
    """Ensure at least one SMTP host is configured.

    Args:
        config: Email configuration to validate.

    Raises:
        ConfigurationError: When smtp_hosts is empty.
    """
    if not config.smtphosts:
        raise ConfigurationError("No SMTP hosts configured (email.smtp_hosts is empty)")


def send_email(
    *,
    config: EmailConfig,
    recipients: str | Sequence[str] | None = None,
    subject: str,
    body: str = "",
    body_html: str = "",
    from_address: str | None = None,
    attachments: Sequence[Path] | None = None,
    transport: Transport | None = None,
) -> bool:
    """Send an email using configured SMTP settings.

    Provides the primary email-sending interface that integrates with
    application configuration while exposing a clean, typed API.

    Args:
        config: Email configuration containing SMTP settings and defaults.
        recipients: Single recipient address, sequence of addresses, or None to use
            config.recipients. When provided, replaces config recipients entirely.
        subject: Email subject line (UTF-8 supported).
        body: Plain-text email body.
        body_html: HTML email body (optional, sent as multipart with plain text).
        from_address: Override sender address. Uses config.from_address when None.
        attachments: Optional sequence of file paths to attach.
        transport: Delivery seam. None uses btx_lib_mail's production SMTP
            transport; tests inject a double here instead of monkeypatching
            :mod:`smtplib`, so they stay independent of the wire protocol.

    Returns:
        True when delivery succeeds; False if the underlying transport
        reports partial failure without raising. Most failures raise
        exceptions rather than returning False.

    Raises:
        ConfigurationError: No SMTP hosts configured, or no from_address or no recipients
            configured and no override provided.
        InvalidRecipientError: A recipient override is not a valid address (a ValueError).
        ValueError: More recipients or attachments than config.recipient_max_count or
            config.attachment_max_count allow (refused before any delivery).
        FileNotFoundError: Required attachment missing or unreadable and
            config.raise_on_missing_attachments is True.
        AttachmentSecurityError: btx_lib_mail's security checks refused an
            attachment (blocked extension or directory, symlink, size, ...)
            and config.attachment_raise_on_security_violation is True.
            Raised before anything is delivered.
        DeliveryError: All SMTP hosts failed for a recipient.

    Side Effects:
        Sends email via SMTP. Logs send attempts at INFO level and failures
        at ERROR level.
    """
    sender = _resolve_sender(config, from_address)
    _validate_smtp_hosts(config)
    recipient_list = _resolve_recipients(config, recipients)

    recording = _FailureRecordingTransport(
        transport if transport is not None else SmtplibTransport(),
        addresses=_SendAddresses(sender=sender, recipients=recipient_list, username=config.smtp_username),
    )

    logger.info(
        "Sending email",
        extra={
            "sender": sender,
            "recipients": recipient_list,
            "subject": subject,
            "has_html": bool(body_html),
            "attachment_count": len(attachments) if attachments else 0,
        },
    )

    try:
        result = btx_send(
            mail_from=sender,
            mail_recipients=recipient_list,
            mail_subject=subject,
            mail_body=body,
            mail_body_html=body_html,
            attachment_file_paths=attachments,
            config=config,
            transport=recording,
        )
    except RuntimeError as exc:
        # btx_lib_mail's RuntimeError names only the failed recipients and the hosts tried; the
        # reason each host refused comes from the recording transport, described so that no text
        # able to carry the credential is kept (see _describe_failure). Masking a configured secret
        # in a log record is adapters/logging/secret_filter.py's job, not this call site's.
        # The traceback goes in a field, URLs cut to their host, never as exc_info: lib_log_rich
        # renders exc_info on every sink, and neither that filter nor its scrubber reaches that text.
        logger.debug("SMTP delivery failed", extra={"smtp_traceback": scrubbed_traceback(exc)})
        raise DeliveryError(recording.explain(exception_text(exc)), host_reasons=recording.host_reasons()) from exc

    if result:
        logger.info(
            "Email sent successfully",
            extra={"sender": sender, "recipients": recipient_list},
        )
    else:
        logger.warning(
            "Email send returned failure",
            extra={"sender": sender, "recipients": recipient_list},
        )

    return result


def send_notification(
    *,
    config: EmailConfig,
    recipients: str | Sequence[str] | None = None,
    subject: str,
    message: str,
    from_address: str | None = None,
    transport: Transport | None = None,
) -> bool:
    """Send a simple plain-text notification email.

    Convenience wrapper for the common case of sending simple notifications
    without HTML or attachments.

    Args:
        config: Email configuration containing SMTP settings.
        recipients: Single recipient address, sequence of addresses, or None to use
            config.recipients. When provided, replaces config recipients entirely.
        subject: Email subject line.
        message: Plain-text notification message.
        from_address: Override sender address. Uses config.from_address when None.
        transport: Delivery seam forwarded to :func:`send_email`.

    Returns:
        True when delivery succeeds; False if the underlying transport
        reports partial failure without raising.

    Raises:
        ConfigurationError: No SMTP hosts configured, or no from_address or no recipients
            configured and no override provided.
        InvalidRecipientError: A recipient override is not a valid address (a ValueError).
        DeliveryError: All SMTP hosts failed for a recipient.

    Side Effects:
        Sends email via SMTP. Logs send attempts.
    """
    return send_email(
        config=config,
        recipients=recipients,
        subject=subject,
        body=message,
        from_address=from_address,
        transport=transport,
    )


__all__ = [
    "send_email",
    "send_notification",
]
