"""The ``--env-file`` parameter type: an existing regular file, and nothing else.

``--env-file`` is read twice: by the configuration loader (lib_layered_config) and by the logging
setup, which takes its ``LOG_*`` lines from the same file. A FIFO can be read only once, so a
process substitution (``--env-file <(...)``) would reach one reader and not the other, and from
lib_layered_config 7.x the loader reads a FIFO and waits for its writer, so a FIFO with none hangs
the command. A device is no ``.env`` either: ``/dev/zero`` would be read up to the loader's size
cap. So anything that is not a regular file is refused as a usage error, naming its kind, before
either reader opens it.

Contents:
    * :class:`EnvFilePath` - the parameter type.
    * :func:`special_kind` - what a non-regular file is, in words.
"""

from __future__ import annotations

import stat
from pathlib import Path
from typing import TYPE_CHECKING

import rich_click as click

if TYPE_CHECKING:
    import os

    from click import Context, Parameter

__all__ = ["EnvFilePath", "special_kind"]

#: The words for each kind of file that is not a regular one, checked in this order.
_KINDS: tuple[tuple[str, int], ...] = (
    ("FIFO", stat.S_IFIFO),
    ("character device", stat.S_IFCHR),
    ("block device", stat.S_IFBLK),
    ("socket", stat.S_IFSOCK),
)


def special_kind(mode: int) -> str | None:
    """What a file with ``mode`` is, in words, when it is not a regular file or a directory.

    Args:
        mode: An ``st_mode`` from ``os.stat``.

    Returns:
        ``"FIFO"``, ``"character device"``, ``"block device"`` or ``"socket"``; ``None`` for a
        regular file, a directory or any kind not named here.

    Examples:
        >>> special_kind(stat.S_IFIFO | 0o600)
        'FIFO'
        >>> special_kind(stat.S_IFREG | 0o600) is None
        True
    """
    file_type = stat.S_IFMT(mode)
    return next((word for word, kind in _KINDS if file_type == kind), None)


class EnvFilePath(click.Path[str]):
    """An existing, readable regular file; a FIFO, device or socket is a usage error.

    Examples:
        >>> EnvFilePath().name
        'file'
    """

    name = "file"

    def __init__(self) -> None:
        super().__init__(exists=True, file_okay=True, dir_okay=False, readable=True)

    def convert(self, value: str | os.PathLike[str], param: Parameter | None, ctx: Context | None) -> str:
        """Check ``value`` the way ``click.Path`` does, then refuse a file that is not a regular one.

        Args:
            value: The path as given on the command line.
            param: The parameter being converted.
            ctx: The current context.

        Returns:
            The path, unchanged.

        Raises:
            click.BadParameter: The path is missing, a directory or unreadable (``click.Path``'s
                own checks), or a FIFO, device or socket.
        """
        path = super().convert(value, param, ctx)
        kind = special_kind(Path(path).stat().st_mode)
        if kind is not None:
            self.fail(f"{path!r} is a {kind}, not a .env file", param, ctx)
        return path
