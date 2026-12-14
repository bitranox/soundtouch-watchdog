"""What systemd says: its version, and whether the installed unit runs after the start.

``self-check`` judges the state, which a unit that never got to run leaves exactly as before: a
``serve`` that dies at its start (``203/EXEC`` when ``ProtectHome=`` hides its executable, or exit
75 when no notifier takes the start message) restarts every ``RestartSec``
(``[watchdog.service_manager] restart_sec_s``) while ``self-check`` still reads "not run yet". So
after the start ``install-service`` also asks systemd (``systemctl show -p`` :data:`SHOWN`, in the
C locale) and names a unit that is not running, or
that restarted since the install started it (``NRestarts`` above what systemd said right after
the start). It asks right after the start and again after every ``self-check``: a ``serve`` that
fails before the last of those reads is named; one that fails after it (exit 75 once its start
message ran out of delivery budget, minutes later) is seen only with ``--wait``, which keeps
reading until the install is verified, or by a later ``self-check``.

``install-service`` runs ``self-check`` through ``systemd-run --service-type=exec`` with the
unit's whole sandbox as ``--property`` options, which systemd knows in full since version
:data:`MINIMUM_SYSTEMD`: :func:`systemd_version` reads it from ``systemctl --version``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["MINIMUM_SYSTEMD", "SHOWN", "UnitStatus", "parse_unit_status", "systemd_version", "unit_failure"]

#: The properties asked for, in ``systemctl show -p`` form.
SHOWN = "ActiveState,SubState,Result,NRestarts,ExecMainStatus"
#: The oldest systemd that knows every property of the sandbox: ``--service-type=exec`` came in
#: 240, ``RestrictSUIDSGID=`` in 242 (a 240 or 241 refuses it as an unknown assignment).
MINIMUM_SYSTEMD = 242
# A unit in these states is up, or on its way up for the first time.
_RUNNING = frozenset({"active", "activating", "reloading"})
# systemd's sub-state between a failed run and the restart Restart= asks for.
_RESTARTING = frozenset({"auto-restart", "auto-restart-queued"})
# The first line of systemctl --version in the C locale: "systemd 259 (259.5-1)", or "systemd 237".
_VERSION = re.compile(r"systemd ([0-9]{1,6})\b")


@dataclass(frozen=True, slots=True, kw_only=True)
class UnitStatus:
    """The unit as ``systemctl show`` reports it.

    Attributes:
        active_state: ``ActiveState`` (``active``, ``activating``, ``failed``, ``inactive``, ...).
        sub_state: ``SubState`` (``running``, ``auto-restart``, ``failed``, ...).
        result: ``Result`` of the last run (``success``, ``exit-code``, ...).
        restarts: ``NRestarts``: restarts ``Restart=`` made.
        exit_status: ``ExecMainStatus``: the main process's last exit status (203 is EXEC).
    """

    active_state: str
    sub_state: str
    result: str
    restarts: int
    exit_status: int


def parse_unit_status(text: str) -> UnitStatus | None:
    """The status from ``systemctl show -p`` :data:`SHOWN` output; ``None`` when a property is missing or not a number.

    Examples:
        >>> parse_unit_status("ActiveState=active\\nSubState=running\\nResult=success\\nNRestarts=0\\nExecMainStatus=0")
        UnitStatus(active_state='active', sub_state='running', result='success', restarts=0, exit_status=0)
        >>> parse_unit_status("ActiveState=active") is None
        True
    """
    shown: dict[str, str] = {}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator:
            shown[name] = value
    try:
        return UnitStatus(
            active_state=shown["ActiveState"],
            sub_state=shown["SubState"],
            result=shown["Result"],
            restarts=int(shown["NRestarts"]),
            exit_status=int(shown["ExecMainStatus"]),
        )
    except KeyError, ValueError:
        return None


def unit_failure(unit_name: str, status: UnitStatus, *, baseline: UnitStatus | None = None) -> str | None:
    """Why the unit is not running, in one line; ``None`` while it runs (or starts for the first time).

    Args:
        unit_name: The unit's file name.
        status: What systemd says now.
        baseline: What it said right after the start; ``None`` when that was not read. A unit
            that runs now but restarted since then failed in between.

    Examples:
        >>> failed = UnitStatus(active_state="activating", sub_state="auto-restart", result="exit-code",
        ...                     restarts=2, exit_status=203)
        >>> print(unit_failure("w.service", failed).replace("; ", ";\\n"))
        w.service is not running: activating/auto-restart (result exit-code, exit status 203, 2 restart(s));
        see journalctl -u w.service
        >>> up = UnitStatus(active_state="active", sub_state="running", result="success", restarts=3, exit_status=75)
        >>> before = UnitStatus(active_state="active", sub_state="running", result="success", restarts=2, exit_status=0)
        >>> print(unit_failure("w.service", up, baseline=before).replace("; ", ";\\n"))
        w.service restarted 1 time(s) since the install started it (last exit status 75);
        see journalctl -u w.service
    """
    see = f"see journalctl -u {unit_name}"
    if status.active_state not in _RUNNING or status.sub_state in _RESTARTING:
        return (
            f"{unit_name} is not running: {status.active_state}/{status.sub_state} (result {status.result}, "
            f"exit status {status.exit_status}, {status.restarts} restart(s)); {see}"
        )
    restarted = 0 if baseline is None else status.restarts - baseline.restarts
    if restarted > 0:
        return (
            f"{unit_name} restarted {restarted} time(s) since the install started it "
            f"(last exit status {status.exit_status}); {see}"
        )
    return None


def systemd_version(text: str) -> int | None:
    """systemd's version from ``systemctl --version`` (C locale); ``None`` when its first line names none.

    Examples:
        >>> systemd_version("systemd 259 (259.5-1)\\n+PAM +AUDIT -SELINUX\\n")
        259
        >>> systemd_version("systemd 237\\n+PAM +AUDIT\\n")
        237
        >>> systemd_version("") is None
        True
    """
    first = next(iter(text.splitlines()), "")
    found = _VERSION.match(first)
    return None if found is None else int(found.group(1))
