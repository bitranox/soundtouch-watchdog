"""Mask every configured secret in a log record before lib_log_rich reads the record.

lib_log_rich's own scrubber masks the extra fields its patterns name, each field whole, and only
after the payload limits have cut the field: it never reads the message, and a secret lying across
the cut keeps its start. This filter replaces the secret's text itself, wherever it stands in the
message or an extra field, and leaves the text around it. The operator's ``scrub_patterns`` and
``LOG_SCRUB_PATTERNS`` keep working beside it.

Contents:
    * :data:`SECRET_SETTINGS` - the settings that hold a secret.
    * :func:`secret_forms` - the texts a configuration's secrets are shown as.
    * :class:`SecretFilter` - the handler filter that replaces them.

Limits:
    * A form shorter than :data:`MIN_FORM_LENGTH` characters is not replaced: it would blank
      unrelated text all over the log. Neither is a blank value.
    * Only a configured secret is known here. A password given as ``send-email --smtp-password`` is
      not in the configuration, and neither is a secret of a profile loaded after logging started
      (``config --profile``).
    * A secret that is an ordinary word is masked in this program's own sentences too, and the gap
      gives the word away. Only a secret that is no word prevents that.
    * The name of a field is not searched: the code that logs chose it, and journal queries and the
      operator's patterns select by it.
    * Only text is searched. A field holding another kind of object is passed on as it is, and so
      is ``exc_info``, which lib_log_rich renders itself: log a traceback as a text field.
    * Fields bound with ``lib_log_rich.runtime.bind`` are added after the filter ran.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, cast
from urllib.parse import quote, urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from lib_layered_config import Config

__all__ = ["MASK", "MIN_FORM_LENGTH", "SECRET_SETTINGS", "SecretFilter", "secret_forms"]

_HEARTBEAT_URL: Final = "watchdog.heartbeat.secret_url"

#: Every setting whose value is a secret: each ``SecretStr`` field of the settings models.
SECRET_SETTINGS: Final = ("email.smtp_password", "watchdog.admin.password", _HEARTBEAT_URL, "watchdog.ntfy.token")

#: What stands in the log where a secret stood; the same text lib_log_rich's scrubber writes.
MASK: Final = "***"

#: The shortest text that is replaced.
MIN_FORM_LENGTH: Final = 4

#: The fields every record has. The others are the ones a caller passed as ``extra``.
_STANDARD_FIELDS: Final = frozenset(logging.makeLogRecord({}).__dict__)


def secret_forms(config: Config) -> tuple[str, ...]:
    """Every text a secret of ``config`` can be shown as in a log record.

    A library quotes a secret as it was written, without the blanks around it, escaped inside a
    ``repr`` (of the text or of its bytes) or percent-encoded. A heartbeat URL also shows up as its
    path and query alone, where an HTTP client names the target without the host.

    Args:
        config: The loaded configuration.

    Returns:
        The texts without duplicates, longest first, so that replacing one in turn never leaves
        the rest of a longer one that starts with it.

    Examples:
        >>> from lib_layered_config import Config
        >>> secret_forms(Config({"watchdog": {"ntfy": {"token": "fake/token"}}}, {}))
        ('fake%2Ftoken', 'fake/token')
        >>> secret_forms(Config({"watchdog": {"ntfy": {"token": "abc"}}}, {}))
        ()
    """
    forms = {
        form
        for setting in SECRET_SETTINGS
        for form in _forms_of(setting, config.get(setting))
        if len(form) >= MIN_FORM_LENGTH
    }
    return tuple(sorted(forms, key=lambda form: (-len(form), form)))


class SecretFilter(logging.Filter):
    """Hands the handler a copy of a record that quotes a secret, with the secret masked.

    The record itself is left as it was logged, because every other handler gets the same object. A
    record that quotes no secret is passed on as it is.

    Args:
        forms: The texts to replace, longest first, as :func:`secret_forms` gives them.

    Examples:
        >>> record = logging.makeLogRecord({"msg": "refused %s", "args": ("fake-token",)})
        >>> SecretFilter(("fake-token",)).filter(record).getMessage()
        'refused ***'
        >>> record.getMessage()
        'refused fake-token'
    """

    def __init__(self, forms: tuple[str, ...]) -> None:
        super().__init__()
        self._forms = forms

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        """The record to handle in place of ``record``; never a refusal, and it never raises.

        A record whose message does not render keeps its arguments, so it fails where it would have
        failed without the filter.
        """
        changes = self._message_changes(record)
        extras: dict[str, object] = {
            name: value for name, value in record.__dict__.items() if name not in _STANDARD_FIELDS
        }
        masked_extras = {name: self._masked_field(value) for name, value in extras.items()}
        if not changes and _same_items(extras, masked_extras):
            return record
        standard = {name: value for name, value in record.__dict__.items() if name in _STANDARD_FIELDS}
        return logging.makeLogRecord({**standard, **changes, **masked_extras})

    def _message_changes(self, record: logging.LogRecord) -> dict[str, object]:
        """The masked message as record fields; empty when the message holds no secret."""
        args: object = ()
        try:
            message = record.getMessage()
        except Exception:
            # Its template is still shown beside the formatting failure, so that is masked instead.
            if not isinstance(record.msg, str):
                return {}
            message, args = record.msg, record.args
        masked = self._masked_text(message)
        return {} if masked is message else {"msg": masked, "args": args}

    def _masked_text(self, text: str) -> str:
        """``text`` with every form replaced; the same object when it holds none."""
        for form in self._forms:
            if form in text:
                text = text.replace(form, MASK)
        return text

    def _masked_field(self, value: object) -> object:
        """``value`` masked at any depth, or :data:`MASK` for a value that cannot be searched."""
        try:
            return self._masked(value)
        except Exception:
            # A list holding itself, or a mapping changed by another thread meanwhile: whether it
            # holds a secret is unknown, and the filter may not raise into the code that logs.
            return MASK

    def _masked(self, value: object) -> object:
        """``value`` with the text inside it masked; the same object when it holds no secret."""
        if isinstance(value, str):
            return self._masked_text(value)
        if isinstance(value, Mapping):
            items = dict(cast("Mapping[object, object]", value))
            masked = {self._masked(key): self._masked(item) for key, item in items.items()}
            return cast("object", value) if _same_items(items, masked) else masked
        for kind in (list, tuple, set, frozenset):
            if isinstance(value, kind):
                members = list(cast("list[object]", value))
                masked_members = [self._masked(member) for member in members]
                if all(new is old for new, old in zip(masked_members, members, strict=True)):
                    return cast("object", value)
                return cast("Callable[[list[object]], object]", kind)(masked_members)
        return value


def _same_items[Key](before: Mapping[Key, object], after: Mapping[Key, object]) -> bool:
    """Whether masking left every key and value the object it was."""
    return len(before) == len(after) and all(
        old_key is new_key and old is new
        for (old_key, old), (new_key, new) in zip(before.items(), after.items(), strict=True)
    )


def _forms_of(setting: str, value: object) -> Iterator[str]:
    """The texts one secret is shown as, however short; none for a blank or a non-text value."""
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str):
        return
    secret = value.strip()
    if not secret:
        return
    yield value
    yield secret
    yield repr(secret)[1:-1]
    # surrogatepass: a byte that is not UTF-8 reaches an environment variable as a lone surrogate,
    # which the strict default refuses, and that would stop logging from starting.
    encoded = secret.encode("utf-8", "surrogatepass")
    yield repr(encoded)[2:-1]
    yield quote(encoded, safe="")
    if setting == _HEARTBEAT_URL:
        yield _path_with_query(secret)


def _path_with_query(url: str) -> str:
    """The request target of ``url``; ``""`` when it cannot be taken apart."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return f"{parts.path}?{parts.query}" if parts.query else parts.path
