"""Domain-specific exceptions for typed error handling at boundaries."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


class ConfigurationError(Exception):
    """Missing, invalid, or incomplete configuration.

    Raised when required configuration values are absent, malformed, or
    logically inconsistent. Typically caught at CLI boundaries to provide
    user-friendly error messages.

    Example:
        >>> from soundtouch_watchdog.domain.errors import ConfigurationError
        >>> err = ConfigurationError("No SMTP hosts configured")
        >>> str(err)
        'No SMTP hosts configured'
    """


class DeliveryError(Exception):
    """Email/notification delivery failed at SMTP level.

    Raised when all configured SMTP hosts fail to accept the message.
    Contains details about the delivery failure for logging and user feedback.

    Attributes:
        host_reasons: Why each host refused, one ``<host>: <reason>`` line per distinct reason
            and without the recipients, for a caller that must not name them; empty when the
            raiser recorded none.

    Example:
        >>> from soundtouch_watchdog.domain.errors import DeliveryError
        >>> err = DeliveryError("Connection refused by smtp.example.com:587")
        >>> str(err)
        'Connection refused by smtp.example.com:587'
        >>> DeliveryError("refused", host_reasons=("smtp.example.com: 535 bad",)).host_reasons
        ('smtp.example.com: 535 bad',)
    """

    def __init__(self, message: str, *, host_reasons: tuple[str, ...] = ()) -> None:
        """Keep the message, and each host's reasons for callers that must not name recipients."""
        super().__init__(message)
        self.host_reasons = host_reasons


class InvalidRecipientError(ValueError):
    """Email address validation failure.

    Raised when a recipient address fails RFC 5321/5322 validation.
    Inherits from ValueError so existing ``except ValueError`` handlers
    continue to catch it during the migration period.

    Example:
        >>> from soundtouch_watchdog.domain.errors import InvalidRecipientError
        >>> err = InvalidRecipientError("Invalid email: not-an-email")
        >>> str(err)
        'Invalid email: not-an-email'
        >>> isinstance(err, ValueError)
        True
    """


class ServiceUnavailableError(Exception):
    """The AfterTouch service did not answer, or answered something unusable.

    Example:
        >>> str(ServiceUnavailableError("connection refused"))
        'connection refused'
    """


class ServiceAuthRequiredError(ServiceUnavailableError):
    """An admin-gated service endpoint answered 401: credentials are needed.

    Example:
        >>> isinstance(ServiceAuthRequiredError("401"), ServiceUnavailableError)
        True
    """


class StateFileMissingError(Exception):
    """The state file, or its directory, does not exist, and this command may not create it.

    Only ``serve`` creates the state file: a command run as another user, or with another
    ``[watchdog.state]`` directory, must not start a state ``serve`` never reads.

    Attributes:
        path: The state file that was looked for.

    Example:
        >>> from pathlib import Path
        >>> StateFileMissingError(Path("/var/lib/w/state.json")).path.name
        'state.json'
    """

    def __init__(self, path: Path) -> None:
        """Name the missing file in the message."""
        super().__init__(f"no state file at {path}: only `serve` creates it (is this the user serve runs as?)")
        self.path = path


class StateFileForeignOwnerError(Exception):
    """The state file belongs to another user than the one running this command.

    A save swaps in a 0o600 file owned by whoever saved, and a lock file a command makes is
    that command's user's: run through ``sudo``, either leaves a file ``serve`` (running as its
    own user) can no longer open. So a command that may not create the state file refuses one
    another user owns before it takes the lock (POSIX; see the state store).

    Attributes:
        path: The state file.
        owner: Its owner, by name where the system knows one, else ``uid <n>``.

    Example:
        >>> from pathlib import Path
        >>> StateFileForeignOwnerError(Path("/var/lib/w/state.json"), owner="watchdog").owner
        'watchdog'
    """

    def __init__(self, path: Path, *, owner: str) -> None:
        """Name the file and its owner in the message."""
        super().__init__(
            f"the state file {path} is owned by {owner}, not by the user running this command: "
            "run it as that user (the user serve runs as), never through sudo"
        )
        self.path = path
        self.owner = owner


class StateUnreadableReason(StrEnum):
    """Why no command can read the state file at all."""

    #: This user may not reach the file (its directory refuses this user) or read it.
    DENIED = "denied"
    #: A directory is where the state file belongs.
    DIRECTORY = "directory"
    #: The path is no name this system accepts: a NUL (Python refuses it), or a character the file
    #: system refuses (EINVAL).
    INVALID_NAME = "invalid-name"
    #: A part of the path is a file, not a directory, so the state file can never exist there.
    NOT_A_DIRECTORY = "not-a-directory"
    #: A name in the path is longer than the system allows (ENAMETOOLONG).
    NAME_TOO_LONG = "name-too-long"
    #: The path runs through a loop of symbolic links (ELOOP), so nothing can follow it.
    LINK_LOOP = "link-loop"
    #: A part of the path is a symbolic link whose target does not exist, so nothing can be made
    #: through it (``mkdir`` meets the link itself: EEXIST).
    DANGLING_LINK = "dangling-link"
    #: ``serve`` may not write where it makes its state directory or its instance lock file
    #: (EACCES, EPERM): a directory it may enter but not write to, or its own lock file it may not
    #: write. Giving the user serve runs as write access there fixes this one.
    NOT_WRITABLE = "not-writable"
    #: ``serve``'s own first look at the state file, before it has made anything, is refused
    #: because an ancestor directory cannot even be entered (EACCES, EPERM on ``stat`` itself, not
    #: on a write): write access would not fix this one; starting serve as the user it is
    #: installed to run as, or pointing the configured directory at one that user can enter, does.
    #: The blocked directory is some ancestor of the configured one, never the configured
    #: directory itself; that case is :attr:`STATE_DIRECTORY_NOT_ENTERABLE`.
    NOT_ENTERABLE = "not-enterable"
    #: The directory ``NOT_ENTERABLE`` names IS the configured ``[watchdog.state]`` directory
    #: itself (every accepted spelling of it, a literal ``..`` included), which ``install-service``
    #: leaves 0o700: a run through sudo is plausible enough to offer giving it back as a remedy,
    #: which no other ancestor on the path is serve's to own.
    STATE_DIRECTORY_NOT_ENTERABLE = "state-directory-not-enterable"
    #: ``serve``'s own first look reaches a directory it may enter, but the state file's own name
    #: is itself a symbolic link whose target lies behind a directory this user cannot enter: no
    #: ancestor on the configured path is at fault, so neither the "point the [watchdog.state]
    #: directory" remedy nor the sudo clause above fits; the link is what to move.
    LINK_TARGET_NOT_ENTERABLE = "link-target-not-enterable"
    #: ``serve``'s instance lock file is there already and another user owns it (``serve`` once
    #: run through ``sudo``), so ``serve``'s own user cannot open it.
    LOCK_FOREIGN_OWNER = "lock-foreign-owner"
    #: The state directory, or the place it would be made, is on a read-only file system (EROFS).
    READ_ONLY = "read-only"
    #: The system refused to make the state directory or the instance lock file for a reason none
    #: of the others names (a full disk, a quota, a device error): quoted as the system words it.
    SYSTEM_REFUSED = "system-refused"


class StateFileUnreadableError(Exception):
    """The user running this command may not reach (or ``serve`` may not set up) the state file, or it is no file.

    ``install-service`` gives ``serve``'s state directory to ``serve``'s user alone (0o700), so
    another user (the owner's login user, most often) is refused even the look at the file's
    owner. Like a file another user owns, that is a user to fix, never an internal error, and it
    is refused before the lock is taken. So is a directory where the state file belongs: no
    command could read it, and the person who made it has to move it. So is a configured path the
    system refuses as a name, cannot follow (a loop of symbolic links, or a link that leads
    nowhere), or where the state file can never exist (a part of the path is a file), which only
    the configuration or the person who made that file can fix. So, for ``serve`` itself, is a
    place it may not make its state directory or its instance lock file in: a directory its user
    may not write to, a lock file another user left, a read-only file system, or another refusal
    of the system, each named as the system gave it. So, before ``serve`` has made anything, is an
    ancestor directory its own first look at the state file cannot even enter: write access would
    not fix that one; starting ``serve`` as the user it is installed to run as, or pointing the
    configured directory at one that user can enter, does.

    Attributes:
        path: The state file.
        reason: Why it cannot be read.
        where: The part of the path at fault (the link that leads nowhere, the directory that may
            not be written to, the lock file), named in the message where the path alone would
            leave the owner searching; the state file otherwise.
        owner: Who owns the lock file another user left; ``None`` for every other reason.
        cause: The system's own words for a refusal no reason names; ``None`` otherwise.

    Example:
        >>> from pathlib import Path
        >>> StateFileUnreadableError(Path("/var/lib/w/state.json")).path.name
        'state.json'
        >>> refused = StateFileUnreadableError(Path("/w/state.json"), reason=StateUnreadableReason.DIRECTORY)
        >>> "is a directory" in str(refused)
        True
        >>> gone = StateFileUnreadableError(
        ...     Path("/w/state.json"), reason=StateUnreadableReason.DANGLING_LINK, where=Path("/w")
        ... )
        >>> "symbolic link that leads nowhere" in str(gone), gone.where.name
        (True, 'w')
        >>> left = StateFileUnreadableError(
        ...     Path("/w/state.json"),
        ...     reason=StateUnreadableReason.LOCK_FOREIGN_OWNER,
        ...     where=Path("/w/state.json.serve.lock"),
        ...     owner="root",
        ... )
        >>> "is owned by root" in str(left), "remove it" in str(left)
        (True, True)
    """

    def __init__(
        self,
        path: Path,
        *,
        reason: StateUnreadableReason = StateUnreadableReason.DENIED,
        where: Path | None = None,
        owner: str | None = None,
        cause: str | None = None,
    ) -> None:
        """Name the file (and the part at fault) in the message, and what to do about it.

        Which of :class:`StateUnreadableReason` the caller passes is itself the decision this
        error renders: whether the blocked directory IS the configured ``[watchdog.state]``
        directory (:attr:`~StateUnreadableReason.STATE_DIRECTORY_NOT_ENTERABLE`, with the sudo
        clause) or merely an ancestor of it (:attr:`~StateUnreadableReason.NOT_ENTERABLE`, without
        it) is decided by the caller, the state-store adapter, which may need
        ``os.path.realpath`` to see past a ``..`` in the configured path - filesystem access the
        domain layer never does itself. Each reason selects one fixed message template, so this
        constructor only formats it and cannot raise.

        Args:
            path: The state file.
            reason: Why it cannot be read.
            where: The part of the path at fault; ``path`` itself when ``None``.
            owner: Who owns the lock file another user left.
            cause: The system's own words for a refusal no reason names.
        """
        self.path = path
        self.reason = reason
        self.where = where if where is not None else path
        self.owner = owner
        self.cause = cause
        super().__init__(
            _UNREADABLE_MESSAGES[reason].format(
                path=path,
                where=self.where,
                owner=owner or "another user",
                cause=cause or "no reason given",
            )
        )


_UNREADABLE_MESSAGES = {
    StateUnreadableReason.DENIED: (
        "the user running this command may not read the state file {path} (permission denied): "
        "run it as the user serve runs as, never through sudo"
    ),
    StateUnreadableReason.DIRECTORY: (
        "the state file {path} is a directory, not a file: move it out of the way, "
        "and serve creates the state file there"
    ),
    StateUnreadableReason.INVALID_NAME: (
        "the state file {path} has a name this system refuses (a control character, or a character its file "
        "system does not allow): point the [watchdog.state] directory at a plain path"
    ),
    StateUnreadableReason.NOT_A_DIRECTORY: (
        "the state file {path} can never exist: a part of its path is a file, not a directory: move that "
        "file out of the way, or point the [watchdog.state] directory elsewhere"
    ),
    StateUnreadableReason.NAME_TOO_LONG: (
        "the state file {path} has a name longer than this system allows: point the [watchdog.state] "
        "directory at a shorter path"
    ),
    StateUnreadableReason.LINK_LOOP: (
        "the state file {path} cannot be reached: its path runs through a loop of symbolic links: fix the "
        "links, or point the [watchdog.state] directory at a plain path"
    ),
    StateUnreadableReason.DANGLING_LINK: (
        "the state file {path} cannot be reached: {where} on its path is a symbolic link that leads nowhere: "
        "point the link at a directory, remove it, or point the [watchdog.state] directory at a plain path"
    ),
    StateUnreadableReason.NOT_WRITABLE: (
        "the state file {path} cannot be set up: the user running this command may not write to {where} "
        "(permission denied): give the user serve runs as write access there, or point the [watchdog.state] "
        "directory at a place it may write"
    ),
    StateUnreadableReason.NOT_ENTERABLE: (
        "the state file {path} cannot be set up: the user running this command may not enter {where} "
        "(permission denied): start serve as the user it is installed to run as, never through sudo, "
        "or point the [watchdog.state] directory at a directory that user can enter"
    ),
    StateUnreadableReason.STATE_DIRECTORY_NOT_ENTERABLE: (
        "the state file {path} cannot be set up: the user running this command may not enter {where} "
        "(permission denied): start serve as the user it is installed to run as, never through sudo, "
        "or point the [watchdog.state] directory at a directory that user can enter; if it was left "
        "behind by a run through sudo, give it back to that user"
    ),
    StateUnreadableReason.LINK_TARGET_NOT_ENTERABLE: (
        "the state file {path} is a symbolic link: the user running this command may not reach its "
        "target (permission denied): point the link, or the [watchdog.state] directory, at a place "
        "that user can reach"
    ),
    StateUnreadableReason.LOCK_FOREIGN_OWNER: (
        "the lock file {where} of the state file {path} is owned by {owner}, not by the user running this "
        "command, which cannot open it: remove it (it holds no state), and run every command as the user "
        "serve runs as, never through sudo"
    ),
    StateUnreadableReason.READ_ONLY: (
        "the state file {path} cannot be set up: {where} is on a read-only file system: point the "
        "[watchdog.state] directory at a writable place, or mount that file system read-write"
    ),
    StateUnreadableReason.SYSTEM_REFUSED: (
        "the state file {path} cannot be set up: the system refused {where} ({cause}): fix that, or point "
        "the [watchdog.state] directory elsewhere"
    ),
}


class StateFileCorruptError(Exception):
    """The state file is not a schema v1 document, and this command may not replace it.

    Moving a corrupt file aside and starting a fresh state writes a new state, which only
    ``serve`` does; ``serve`` then reports the moved file in its next message.

    Attributes:
        path: The corrupt state file, left where it was.

    Example:
        >>> from pathlib import Path
        >>> StateFileCorruptError(Path("/var/lib/w/state.json")).path.name
        'state.json'
    """

    def __init__(self, path: Path) -> None:
        """Name the corrupt file in the message."""
        super().__init__(f"the state file {path} is corrupt: `serve` moves it aside on its next pass and starts over")
        self.path = path


class SettingsFromNewerVersionError(Exception):
    """A newer version wrote the changed settings, so this one takes no change; the configuration holds.

    Example:
        >>> str(SettingsFromNewerVersionError())
        'nothing can be changed: a newer version of the watchdog wrote the settings file'
    """

    def __init__(self) -> None:
        """Say who can change them."""
        super().__init__("nothing can be changed: a newer version of the watchdog wrote the settings file")


class SettingsNotStoredError(Exception):
    """A changed setting could not be stored; what was stored before still holds.

    Example:
        >>> str(SettingsNotStoredError("No space left on device"))
        'the setting was not stored: No space left on device'
    """

    def __init__(self, cause: str) -> None:
        """Name the cause in the message."""
        super().__init__(f"the setting was not stored: {cause}")
        self.cause = cause


class StateLockTimeoutError(Exception):
    """The state lock was not free within the time the caller would wait.

    Attributes:
        lock_path: The lock file another process holds.
        timeout_s: How long the caller waited.

    Example:
        >>> from pathlib import Path
        >>> "waited 5 s" in str(StateLockTimeoutError(Path("/s/state.json.lock"), timeout_s=5))
        True
    """

    def __init__(self, lock_path: Path, *, timeout_s: float) -> None:
        """Name the lock and the wait in the message."""
        super().__init__(f"the state lock {lock_path} is held by another process; waited {timeout_s:g} s")
        self.lock_path = lock_path
        self.timeout_s = timeout_s


class StateLockBusyError(StateLockTimeoutError):
    """A pass found the state lock held past its bound, and ran without reading or writing anything.

    ``serve`` never waits for the lock without a bound: a holder that does not let go (a hung
    command, a queue of them) costs one skipped pass, counted like any pass that raises, never a
    hung watchdog.

    Attributes:
        lock_path: The lock file another process holds.
        timeout_s: The bound the pass waited.

    Example:
        >>> from pathlib import Path
        >>> busy = StateLockBusyError(Path("/s/state.json.lock"), timeout_s=330)
        >>> isinstance(busy, StateLockTimeoutError), "skipped" in str(busy)
        (True, True)
    """

    def __init__(self, lock_path: Path, *, timeout_s: float) -> None:
        """Name the lock and the bound in the message."""
        super().__init__(lock_path, timeout_s=timeout_s)
        self.args = (f"the state lock {lock_path} stayed held past {timeout_s:g} s; this pass was skipped",)


class StateLockWaitStoppedError(Exception):
    """A stop was asked for while waiting for the state lock; nothing was read or written.

    ``serve`` gives up a lock wait between two slices once SIGTERM or SIGINT arrived, so it stops
    within a slice instead of after the whole bound. It is a stop, not a failing pass.

    Attributes:
        lock_path: The lock file waited on.

    Example:
        >>> from pathlib import Path
        >>> "stopped while waiting" in str(StateLockWaitStoppedError(Path("/s/state.json.lock")))
        True
    """

    def __init__(self, lock_path: Path) -> None:
        """Name the lock the wait was for."""
        super().__init__(f"stopped while waiting for the state lock {lock_path}")
        self.lock_path = lock_path


class StartMessageUndeliveredError(Exception):
    """``serve``'s start message was not delivered, so ``serve`` does not go on running.

    A watchdog that cannot alert must not run quietly (M2 global constraints): the start message
    is the first proof that an alert can get through, and no notifier took it (a notifier that
    raised counts as one that failed).

    Attributes:
        reasons: Each notifier's failure, by notifier name, in the notifier's own secret-free words.

    Example:
        >>> str(StartMessageUndeliveredError({"ntfy": "the ntfy server answered HTTP 503"}))
        'the start message was delivered by no notifier (ntfy: the ntfy server answered HTTP 503); serve ...'
    """

    def __init__(self, reasons: Mapping[str, str]) -> None:
        """Name every notifier and why it failed in the message."""
        said = "; ".join(f"{name}: {reason}" for name, reason in reasons.items())
        super().__init__(
            f"the start message was delivered by no notifier ({said}); serve does not run without a way to alert"
        )
        self.reasons = dict(reasons)


class ServeAlreadyRunsError(Exception):
    """Another ``serve`` already runs on this state file, so this one does not start.

    Two ``serve`` processes on one state (the unit and a manual run as the same user, or two
    compose replicas) would both send the start message and every alert, and each would write the
    failing passes from its own memory over the other's. ``serve`` holds ``<state file>.serve.lock``
    for its whole run; ``accept``, ``self-check`` and a repair command never take it.

    Attributes:
        path: The state file the other ``serve`` runs on.

    Example:
        >>> from pathlib import Path
        >>> refused = ServeAlreadyRunsError(Path("/var/lib/w/state.json"))
        >>> refused.path.name, str(refused).startswith("serve already runs for ")
        ('state.json', True)
    """

    def __init__(self, path: Path) -> None:
        """Name the state file in the message, and what to do about it."""
        super().__init__(
            f"serve already runs for {path}: stop it before starting another (accept and self-check need no stop)"
        )
        self.path = path


class StateLockNotHeldError(RuntimeError):
    """The state was read or written without holding its lock: a programming error, never a user's.

    Example:
        >>> isinstance(StateLockNotHeldError("save"), RuntimeError)
        True
    """


def _dotted(version: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version)


class SqliteTooOldError(Exception):
    """The SQLite library this Python links is older than the oldest the Wi-Fi store runs on.

    Attributes:
        found: The linked library's version.
        floor: The oldest version the store runs on.

    Example:
        >>> str(SqliteTooOldError((3, 29, 9), floor=(3, 30, 0)))
        'SQLite 3.29.9 is linked, but the Wi-Fi store needs SQLite 3.30.0 or newer'
    """

    def __init__(self, found: tuple[int, int, int], *, floor: tuple[int, int, int]) -> None:
        """Name both versions in the message."""
        super().__init__(
            f"SQLite {_dotted(found)} is linked, but the Wi-Fi store needs SQLite {_dotted(floor)} or newer"
        )
        self.found = found
        self.floor = floor


class DatabaseMissingError(Exception):
    """The watchdog's database does not exist, and this command may not create it.

    Only ``serve`` creates it, once sampling runs; a reader (the ``wifi report`` command) refuses.

    Attributes:
        path: The database file that was looked for.

    Example:
        >>> from pathlib import Path
        >>> DatabaseMissingError(Path("/var/lib/w/watchdog.sqlite")).path.name
        'watchdog.sqlite'
    """

    def __init__(self, path: Path) -> None:
        """Name the missing file in the message."""
        super().__init__(f"no database at {path}: only `serve` creates it, once Wi-Fi sampling runs")
        self.path = path


class DatabaseNewerError(Exception):
    """The database's schema is newer than this release knows (a downgrade), so it is left untouched.

    Attributes:
        path: The database file.
        stored: The schema version the file holds.
        known: The newest schema version this release knows.

    Example:
        >>> from pathlib import Path
        >>> str(DatabaseNewerError(Path("/s/watchdog.sqlite"), stored=2, known=1))
        'the database /s/watchdog.sqlite is at schema version 2, newer than 1, the newest this release knows: ...'
    """

    def __init__(self, path: Path, *, stored: int, known: int) -> None:
        """Name the file and both versions in the message."""
        super().__init__(
            f"the database {path} is at schema version {stored}, newer than {known}, the newest this release knows: "
            "it is left untouched and Wi-Fi sampling stays off (a newer release wrote it)"
        )
        self.path = path
        self.stored = stored
        self.known = known


class DatabaseOlderError(Exception):
    """A reader found the database at an older schema than this release knows; only ``serve`` migrates it.

    Attributes:
        path: The database file.
        stored: The schema version the file holds (0 for a file no migration has run on).
        known: The schema version this release reads.

    Example:
        >>> from pathlib import Path
        >>> DatabaseOlderError(Path("/s/watchdog.sqlite"), stored=0, known=1).stored
        0
    """

    def __init__(self, path: Path, *, stored: int, known: int) -> None:
        """Name the file and both versions in the message."""
        super().__init__(
            f"the database {path} is at schema version {stored}, older than {known}: "
            "`serve` migrates it on its next start, a reader never does"
        )
        self.path = path
        self.stored = stored
        self.known = known


class StoreFault(StrEnum):
    """What kind of fault the watchdog's database reported, as the sampler counts its warnings."""

    #: The lock was not free within the busy timeout (``SQLITE_BUSY``, ``SQLITE_LOCKED``).
    BUSY = "busy"
    #: The disk (or a quota) is full (``SQLITE_FULL``).
    FULL = "full"
    #: The file is damaged or is no database (``SQLITE_CORRUPT``, ``SQLITE_NOTADB``).
    DAMAGED = "damaged"
    #: Anything else.
    OTHER = "other"


class WifiStoreError(Exception):
    """The watchdog's database refused an open, a read or a write; :attr:`fault` names what kind.

    The store raises it for every refusal SQLite reports, with SQLite's own error as its
    ``__cause__``, so a caller tells a busy database from a full disk from a damaged file without
    importing ``sqlite3``. The message carries SQLite's words, never a sample's data.

    Attributes:
        fault: What kind of fault it is.
        detail: The database's own message.

    Example:
        >>> str(WifiStoreError("database is locked", fault=StoreFault.BUSY))
        'the Wi-Fi store refused (busy): database is locked'
    """

    def __init__(self, detail: str, *, fault: StoreFault) -> None:
        """Name the fault and the database's own message in the message."""
        super().__init__(f"the Wi-Fi store refused ({fault}): {detail}")
        self.fault = fault
        self.detail = detail


#: Every refusal of the stored samples a reader has to expect. ``serve`` and ``wifi report`` both
#: catch this tuple, so one added to the store cannot be known to one of them only.
WIFI_STORE_REFUSALS: Final = (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    WifiStoreError,
)


class WifiReportTooSlowError(Exception):
    """The samples of one Wi-Fi report could not be read in the time a pass may spend on it.

    Attributes:
        budget_s: The time it was given, in seconds.

    Example:
        >>> str(WifiReportTooSlowError(25.0))
        'reading its samples took longer than 25 s; a smaller report_days reads fewer'
    """

    def __init__(self, budget_s: float) -> None:
        """Name the budget in the message."""
        super().__init__(f"reading its samples took longer than {budget_s:g} s; a smaller report_days reads fewer")
        self.budget_s = budget_s


__all__ = [
    "WIFI_STORE_REFUSALS",
    "ConfigurationError",
    "DatabaseMissingError",
    "DatabaseNewerError",
    "DatabaseOlderError",
    "DeliveryError",
    "InvalidRecipientError",
    "ServeAlreadyRunsError",
    "ServiceAuthRequiredError",
    "ServiceUnavailableError",
    "SettingsFromNewerVersionError",
    "SettingsNotStoredError",
    "SqliteTooOldError",
    "StartMessageUndeliveredError",
    "StateFileCorruptError",
    "StateFileForeignOwnerError",
    "StateFileMissingError",
    "StateFileUnreadableError",
    "StateLockBusyError",
    "StateLockNotHeldError",
    "StateLockTimeoutError",
    "StateLockWaitStoppedError",
    "StateUnreadableReason",
    "StoreFault",
    "WifiReportTooSlowError",
    "WifiStoreError",
]
