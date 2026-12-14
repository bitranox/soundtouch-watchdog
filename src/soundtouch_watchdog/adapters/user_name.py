"""Who runs a command, as a name for its log line and its output: never proof of identity.

``SUDO_USER`` names the person behind sudo (the account the command runs as is ``serve``'s), else
the login name; both can be set by the caller, so their control characters never reach a line.
When neither gives a name, the numeric user id does: a container run as a bare ``UID:GID`` has no
passwd entry and sets no ``USER`` or ``LOGNAME``, and ``getpass.getuser`` then raises
``OSError``. The name is only logged and printed, so a command never fails for want of it.
"""

from __future__ import annotations

import getpass
import os
from typing import TYPE_CHECKING

from soundtouch_watchdog.domain.text import strip_control_characters

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

__all__ = ["this_user", "who_runs"]


def who_runs(*, environ: Mapping[str, str], login: Callable[[], str], uid: Callable[[], int]) -> str:
    """Name who runs the command: ``SUDO_USER``, else the login name, else ``uid N``.

    Args:
        environ: The process environment, read for ``SUDO_USER``.
        login: The login name (``getpass.getuser``); it raises ``OSError`` when there is none.
        uid: The numeric user id.

    Returns:
        The name, with control characters taken out; never empty.

    Examples:
        >>> who_runs(environ={"SUDO_USER": "ali\\x1bce"}, login=lambda: "serve", uid=lambda: 1000)
        'alice'
        >>> who_runs(environ={}, login=lambda: "serve", uid=lambda: 1000)
        'serve'
        >>> def nameless() -> str:
        ...     raise OSError("No username set in the environment")
        >>> who_runs(environ={}, login=nameless, uid=lambda: 10001)
        'uid 10001'
        >>> who_runs(environ={}, login=lambda: "\\x1b", uid=lambda: 10001)
        'uid 10001'
    """
    sudo = strip_control_characters(environ.get("SUDO_USER", ""))
    if sudo:
        return sudo
    try:
        name = strip_control_characters(login())
    except OSError:
        name = ""
    if name:
        return name
    return f"uid {uid()}"


def this_user() -> str:
    """Name who runs this process, from its environment, its login and its user id (:func:`who_runs`)."""
    return who_runs(environ=os.environ, login=getpass.getuser, uid=os.getuid)
