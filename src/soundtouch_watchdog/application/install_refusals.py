"""What ``install-service`` refuses before it writes anything (exit 78), each named to the owner.

:class:`InstallRefusedError` carries one line per problem. The checks, in the order
:func:`~.install_service.install_service` runs them:

* the host: the command run as root (:func:`check_host`);
* the names: a user or group name systemd or useradd would refuse, root or root's group as the
  run user, a unit name systemd would not take as a plain service (:func:`check_names`);
* the caller's environment: no ``LIB_LAYERED_CONFIG_ETC``, which moves the drop-in where
  ``serve`` never looks (:func:`check_environment`);
* the executable (:func:`checked_executable`): one the request names or the running one, as an
  absolute path, never under a home directory (``ProtectHome=`` hides it) - named, through its
  symlinks, or as the interpreter its ``#!`` line runs, each as named and as resolved, against
  every home directory as named and as resolved;
* the accounts: a run user or group that does not exist (the commands that create them are
  named, never run), uid or gid 0, and an executable the run user cannot read and execute
  (:func:`check_accounts_and_executable`);
* a configuration drop-in that is already there with other content (:func:`check_dropin_free`);
* a unit file install-service did not write, a masked unit, or one it wrote for a different
  ``--profile`` (:func:`check_unit_free`): the drop-in is written first, so this is checked before
  either file is;
* a systemd older than :data:`~.unit_status.MINIMUM_SYSTEMD` (:func:`check_systemd`).

``--print`` meets only the name, environment and executable checks: what it cannot render, or
what would make it show a file ``serve`` never reads.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from .install_ports import ExecutableAccess
from .systemd_unit import UNIT_HEADER, dropin_matches
from .unit_status import MINIMUM_SYSTEMD, systemd_version

#: The two quoted unit words install-service's own ExecStart= line renders a ``--profile`` as
#: (see :func:`~.systemd_unit.render_unit`, :func:`~.systemd_unit.argument_word`): matched in an
#: existing unit's text to read which profile it already runs.
_PROFILE_ARGUMENT = re.compile(r'"--profile"\s+"((?:[^"\\]|\\.)*)"')

if TYPE_CHECKING:
    from .install_ports import (
        Account,
        CommandResult,
        ExecutableTarget,
        HostFacts,
        InstallFiles,
        InstallPlan,
        InstallPorts,
    )
    from .systemd_unit import RunIdentity

__all__ = [
    "InstallRefusedError",
    "check_accounts_and_executable",
    "check_dropin_free",
    "check_environment",
    "check_host",
    "check_names",
    "check_systemd",
    "check_unit_free",
    "checked_executable",
]

# useradd's own rule for a portable name (shadow-utils), which also keeps a name from reading as
# an option to useradd or systemd-run.
_ACCOUNT_NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
# A unit name systemd accepts, a plain (not template) service.
_UNIT_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,246}\.service")
_ROOT_ID = 0
_SYSTEM_WIDE = (
    "install it system-wide, with a Python outside every home directory (for example "
    "UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools UV_PYTHON_INSTALL_DIR=/opt/uv-python "
    "UV_MANAGED_PYTHON=1 uv tool install --python 3.15 soundtouch-watchdog), and name it with --exec"
)


class InstallRefusedError(Exception):
    """The install cannot go ahead; nothing was written (exit 78).

    Attributes:
        problems: One line each, as the owner reads them.
    """

    def __init__(self, *problems: str) -> None:
        """Keep every problem; the message joins them."""
        super().__init__("; ".join(problems))
        self.problems = problems


def check_host(host: HostFacts) -> None:
    """Refuse a caller that is not root."""
    if not host.root:
        raise InstallRefusedError(
            "install-service writes to /etc/systemd/system and the configuration's app layer: run it as "
            "root (sudo), or with --print to see what it would write"
        )


def check_environment(host: HostFacts) -> None:
    """Refuse ``LIB_LAYERED_CONFIG_ETC`` in the caller's environment: the drop-in would go where serve never looks."""
    if host.config_etc is None:
        return
    raise InstallRefusedError(
        f"LIB_LAYERED_CONFIG_ETC is set ({host.config_etc}): it moves the configuration's app layer, so the "
        "drop-in would go where serve, started by systemd without it, never looks. Run install-service "
        "without it (plain sudo drops it; sudo -E keeps it)"
    )


def check_names(identity: RunIdentity, *, unit_name: str) -> None:
    """Refuse a user, group or unit name systemd or useradd would not take, and root as the run user or group."""
    problems = [
        f"{what} {name!r} is not a name useradd and systemd accept (lowercase letters, digits, '_' and '-', "
        "at most 32, not starting with a digit or '-')"
        for what, name in (("--user", identity.user), ("--group", identity.group))
        if not _ACCOUNT_NAME.fullmatch(name)
    ]
    if identity.user == "root":
        problems.append("--user root: serve never runs as root; create a system user for it")
    if identity.group == "root":
        problems.append("--group root: serve never runs with root's group; create a system group for it")
    if not _UNIT_NAME.fullmatch(unit_name):
        problems.append(
            f"--unit-name {unit_name!r} is not a plain systemd service name "
            "(letters, digits, '_', '.' and '-', ending in .service)"
        )
    elif ":" in unit_name:
        # The state directory is named after the unit, and StateDirectory=a:b makes a link b to a.
        problems.append(
            f"--unit-name {unit_name!r} has a ':', which the unit's StateDirectory= (named after it) would "
            "read as a link: choose a name without ':'"
        )
    if problems:
        raise InstallRefusedError(*problems)


def checked_executable(named: str | None, *, ports: InstallPorts) -> PurePosixPath:
    """The unit's executable: ``named`` (``--exec``) or the running one, absolute and outside every home.

    Args:
        named: ``--exec``; ``None`` for the running executable.
        ports: The running executable, what it resolves to and runs, and where homes are.

    Returns:
        The executable as the unit names it.

    Raises:
        InstallRefusedError: There is none, it is relative, or it (or its interpreter) is under a home.
    """
    found = named if named is not None else ports.running_executable()
    if found is None:
        raise InstallRefusedError(
            "the running command is no soundtouch-watchdog executable a Linux unit can start (python -m, or "
            "another platform): name the one the service runs with --exec PATH"
        )
    path = PurePosixPath(found)
    if not path.is_absolute():
        raise InstallRefusedError(f"the executable {found!r} is not an absolute path")
    _check_out_of_homes(path, target=ports.resolve_executable(path), homes=ports.home_directories())
    return path


def _check_out_of_homes(path: PurePosixPath, *, target: ExecutableTarget, homes: tuple[PurePosixPath, ...]) -> None:
    # The kernel walks the named paths (ProtectHome= hides a home on them even when the file
    # links out of it); the resolved ones are where the files are (a link into a home is hidden).
    named = target.interpreter_named or target.interpreter
    for found, what in (
        (path, f"the executable {path} is"),
        (target.resolved, f"the executable {path} resolves to {target.resolved},"),
        (named, f"the executable {path} runs {named} (its #! line),"),
        (target.interpreter, f"the executable {path} runs {named} (its #! line), resolving to {target.interpreter},"),
    ):
        home = None if found is None else next((root for root in homes if found.is_relative_to(root)), None)
        if home is not None:
            raise InstallRefusedError(
                f"{what} under {home}, which the unit's ProtectHome= hides from the service (an install as root "
                "with uv tool or pipx lands in /root/.local, and uv's own Python in /root/.local/share): "
                + _SYSTEM_WIDE
            )


def check_accounts_and_executable(plan: InstallPlan, *, ports: InstallPorts) -> None:
    """Refuse a run user or group that is missing or root's, and an executable the run user cannot run."""
    identity = plan.identity
    user = ports.accounts.user(identity.user)
    gid = ports.accounts.group(identity.group)
    if user is None or gid is None:
        raise InstallRefusedError(*_missing_accounts(identity, user_missing=user is None, group_missing=gid is None))
    if user.uid == _ROOT_ID:
        raise InstallRefusedError(f"the user {user.name} has uid 0 (root): serve never runs as root")
    if gid == _ROOT_ID:
        raise InstallRefusedError(f"the group {identity.group} has gid 0 (root's): serve never runs with root's group")
    _check_executable(plan.executable, user=user, gid=gid, ports=ports)


def _missing_accounts(identity: RunIdentity, *, user_missing: bool, group_missing: bool) -> list[str]:
    # The group first: the useradd line names it, so it has to exist before the user is made.
    missing: list[str] = []
    if group_missing:
        missing.append(
            f"the group {identity.group} does not exist; install-service never creates it: "
            f"groupadd --system {identity.group}"
        )
    if user_missing:
        missing.append(
            f"the user {identity.user} does not exist; install-service never creates it: "
            f"useradd --system --no-create-home --shell /usr/sbin/nologin --gid {identity.group} {identity.user}"
        )
    return missing


def _check_executable(path: PurePosixPath, *, user: Account, gid: int, ports: InstallPorts) -> None:
    access = ports.inspect_executable(path, account=user, gid=gid)
    if access is ExecutableAccess.MISSING:
        raise InstallRefusedError(f"the executable {path} does not exist")
    if access is ExecutableAccess.DENIED:
        raise InstallRefusedError(
            f"the user {user.name} may not read and execute {path} or the interpreter it runs (or search a "
            "directory above them): install it where every user can run it"
        )


def check_dropin_free(plan: InstallPlan, *, files: InstallFiles) -> None:
    """Refuse a drop-in that is already there with other content: install-service never replaces it."""
    present = files.read(plan.dropin.path)
    if present is None or dropin_matches(present, plan.state_directory):
        return
    raise InstallRefusedError(
        f"{plan.dropin.path} is already there with other content: install-service does not replace it. "
        "Move it aside (keep what you need of it in another file), then run install-service again"
    )


def check_unit_free(plan: InstallPlan, *, files: InstallFiles, profile: str | None) -> None:
    """Refuse a unit file install-service did not write, a masked unit, and one of another profile.

    A mask is a link to ``/dev/null``, which reads as an empty file; a real file in its place
    would unmask the unit. Any other file whose first line is not :data:`~.systemd_unit.UNIT_HEADER`
    is the owner's own, never overwritten (unchanged by this refusal: it already stops here, and
    is reported the same way as before).

    A unit install-service DID write, but for a different ``--profile`` than this run's (owner
    decision), is refused too: the state directory follows the unit name's stem, not the
    profile, so re-pointing it at another site would silently retire the first profile's speakers and seed
    the second from their last-known-goods, with the output saying only "replaced".

    Args:
        plan: What would be written.
        files: Reads the unit (and follows a link in its place).
        profile: This run's ``--profile``; ``None`` for none.
    """
    path = plan.unit.path
    target = files.link_target(path)
    if target is not None:
        what = "the unit is masked" if target == "/dev/null" else f"it is a link to {target}"
        raise InstallRefusedError(
            f"{path}: {what}; install-service does not replace it. Run systemctl unmask {plan.unit_name} "
            "first (or move the link aside), then run install-service again"
        )
    present = files.read(path)
    if present is None:
        return
    text = present.decode("utf-8", "replace")
    if text.split("\n", 1)[0] != UNIT_HEADER:
        raise InstallRefusedError(
            f"{path} is already there and was not written by install-service: it does not replace it. "
            "Move it aside (keep what you need of it in another file), or name another unit with --unit-name, "
            "then run install-service again"
        )
    existing = _unit_profile(text)
    if existing != profile:
        raise InstallRefusedError(
            f"{path} already runs {plan.unit_name} for {_profile_label(existing)}, not "
            f"{_profile_label(profile)}: install-service does not re-point one profile's unit at "
            f"another site, since its state directory {plan.state_directory} follows the unit name, "
            "not the profile. Give this site its own unit with --unit-name, or remove the old one "
            f"first: systemctl disable --now {plan.unit_name}, delete {path}, and remove or move aside "
            f"{plan.state_directory} (systemd keeps it after both, and the new site would start from "
            "the old site's speakers); then run install-service again"
        )


def _unit_profile(unit_text: str) -> str | None:
    """The ``--profile`` an existing unit's ``ExecStart=`` names; ``None`` when it names none."""
    match = _PROFILE_ARGUMENT.search(unit_text)
    if match is None:
        return None
    return match.group(1).replace("$$", "$").replace('\\"', '"').replace("\\\\", "\\").replace("%%", "%")


def _profile_label(profile: str | None) -> str:
    return "no profile" if profile is None else f"profile {profile!r}"


def check_systemd(result: CommandResult) -> None:
    """Refuse a systemd older than :data:`~.unit_status.MINIMUM_SYSTEMD`, or one whose version is unreadable."""
    version = systemd_version(result.stdout) if result.returncode == 0 else None
    if version is not None and version >= MINIMUM_SYSTEMD:
        return
    first = next((line for line in (result.stdout + "\n" + result.stderr).splitlines() if line.strip()), "")
    found = (
        f"this host has systemd {version}"
        if version is not None
        else f"systemctl --version (exit {result.returncode}) named none: {first}"
    )
    raise InstallRefusedError(
        f"install-service needs systemd {MINIMUM_SYSTEMD} or newer (it checks the service with systemd-run "
        f"--service-type=exec in the unit's sandbox, RestrictSUIDSGID= included); {found}"
    )
