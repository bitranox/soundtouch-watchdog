"""A login with no name: what ``getpass.getuser`` does in a container run as a bare ``UID:GID``."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["NamelessLogin"]


@dataclass(frozen=True, slots=True)
class NamelessLogin:
    """Raises what ``getpass.getuser`` raises when no variable names the user and no passwd entry does.

    Attributes:
        error: The ``OSError`` ``getpass.getuser`` raises.

    Examples:
        >>> NamelessLogin(OSError("No username set in the environment"))()
        Traceback (most recent call last):
        ...
        OSError: No username set in the environment
    """

    error: OSError

    def __call__(self) -> str:
        """Raise :attr:`error`: there is no name to give."""
        raise self.error
