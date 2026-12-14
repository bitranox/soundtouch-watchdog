"""Deploy default configuration to app/host/user target directories.

lib_layered_config merges a layer's ``config.d/*.toml`` AFTER its ``config.toml``, so a companion
deployed with active values would shadow every value the owner sets in ``config.toml``. The
companions are therefore deployed with every value commented out (:func:`commented_example`): each
key stays in place as an example with its default, and ``config.toml`` decides. Only the PACKAGED
default layer, which ``config-deploy`` never writes, keeps the active values.

The commented companions are written into a scratch copy of the packaged source and deployed from
there, so the library compares a second deploy against what it deployed (nothing churns, no
``.ucf`` copy with active values). Its default file modes, which it would read from the source's
``[lib_layered_config.default_permissions]``, then come from its own defaults, which the packaged
section repeats.

A companion an earlier release shipped and this one no longer does is removed from every
``config.d`` the deploy writes, but only while its bytes are exactly a commented form an earlier
``config-deploy`` wrote (:data:`FORMER_COMPANIONS`): such a file sets nothing. One that differs may
hold a value its owner uncommented, which still applies, so it stays and a warning names it.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

import tomlkit
from lib_layered_config import DeployAction, DeployResult, deploy_config

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.config.loader import get_default_config_path, validate_profile
from soundtouch_watchdog.domain.text import exception_text

if TYPE_CHECKING:
    import os
    from collections.abc import Iterable, Sequence

    from soundtouch_watchdog.domain.enums import DeployTarget

logger = logging.getLogger(__name__)

_DEPLOYED_ACTIONS = frozenset({DeployAction.CREATED, DeployAction.OVERWRITTEN})
#: Each companion an earlier release shipped and this one does not, with the SHA-256 of every
#: commented form ``config-deploy`` wrote for it: ``commented_example`` of the file as each commit
#: that changed it held it (0.1.0 is the first form, 0.1.1 the last). Only those bytes are
#: removed; whatever else sits at the name may carry an owner's value.
FORMER_COMPANIONS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "60-watchdog.toml": frozenset(
            {
                "59e61d40cc900e4b01612977b2c16e6729f6f6b7d98447164fdd761c620af89f",  # 0.1.0
                "ab5f7417bb3036999d4b97623d4d26e62fb6d853af05cf912fcd10fe052341bb",
                "053bc5d0a1f8fe1906e9984dda07e104288a454152fee77c0cf75d00d30a608c",
                "3d4222bff4a48cbdd6c5061a191f587dd095a2cb2b5a4d72ee17d4189aebe69b",
                "45e4b572eefda6613c7f2f651c341233f8b20358d1684ce748208f538d4942a2",
                "ddbab611c31e4796be15fa71f323b447a023fd2c42d907a5a59dffa5964dc6d8",
                "dccfbf60cd17ec2f49e975d9824195fc94e056af5a14377903ea6e67d1ae4aaa",
                "0c1160f65c7d00aa94135bb18b25a6bcd5390f2e3d583f670dc95fac32f4b5b7",
                "ed6adf82584392f5254c78bd77b6e55bb8c5c414ed11c2169b3c2ffae18898cc",
                "0cad5c4167085e0c97f22f7a915cd6f30612c508795206ea0465efc3e15772e9",
                "fbc93389ed1adb2863543db7c04fff6887ee17ef6019226530d997ea3163fdf0",  # 0.1.1
            }
        ),
    }
)
# Larger than any form config-deploy wrote (16 KB at most), so a larger file is never read whole.
_FORMER_FORM_MAX_BYTES = 65_536
_EXAMPLE_HEADER = (
    "# config-deploy writes this file with every value commented out, each with its default, as an\n"
    "# example. Set your values in this layer's own file, beside this config.d directory (config.toml\n"
    "# for the app and user layers, hosts/<hostname>.toml for a host layer): a value set here would be\n"
    "# merged AFTER it and win over it.\n"
    "\n"
)


def commented_example(text: str) -> str:
    """``text``, a TOML companion, with every value commented out and its tables kept.

    Every line that sets a key gets ``# `` in front; comments, blank lines and table headers stay,
    so an owner who uncomments a key finds it under its table.

    Args:
        text: A packaged companion; every value on a line of its own.

    Returns:
        The commented example, headed by a note saying where to set values instead.

    Raises:
        ValueError: A value spread over several lines, which commenting line by line breaks or
            leaves active; the packaged companions hold none.

    Examples:
        >>> print(commented_example("[a]\\nkey = 1\\n"), end="")
        # config-deploy writes this file with every value commented out, each with its default, as an
        # example. Set your values in this layer's own file, beside this config.d directory (config.toml
        # for the app and user layers, hosts/<hostname>.toml for a host layer): a value set here would be
        # merged AFTER it and win over it.
        <BLANKLINE>
        [a]
        # key = 1
    """
    lines = [
        line if not line.strip() or line.lstrip().startswith(("#", "[")) else f"# {line}"
        for line in text.splitlines(keepends=True)
    ]
    commented = _EXAMPLE_HEADER + "".join(lines)
    try:
        left = _values(tomlkit.parse(commented).unwrap())
    except ValueError as exc:  # tomlkit's ParseError
        raise ValueError(f"the companion cannot be commented out line by line: {exception_text(exc)}") from None
    if left:
        raise ValueError(f"the companion cannot be commented out line by line: {', '.join(left)} stay active")
    return commented


def _values(table: Mapping[str, Any], prefix: str = "") -> list[str]:
    found: list[str] = []
    for key, value in table.items():
        if isinstance(value, Mapping):
            found.extend(_values(cast("Mapping[str, Any]", value), f"{prefix}{key}."))
        else:
            found.append(f"{prefix}{key}")
    return found


def _example_source(packaged: Path, scratch: Path) -> Path:
    """A copy of the packaged source in ``scratch``, its companions commented out; returns its config file."""
    source = scratch / packaged.name
    shutil.copyfile(packaged, source)
    companions = source.with_suffix(".d")
    companions.mkdir()
    for companion in sorted(packaged.with_suffix(".d").iterdir()):
        if companion.is_file():
            text = companion.read_text(encoding="utf-8")
            (companions / companion.name).write_bytes(commented_example(text).encode("utf-8"))
    return source


def deploy_configuration(
    *,
    targets: Sequence[DeployTarget],
    force: bool = False,
    profile: str | None = None,
    set_permissions: bool | None = None,
    dir_mode: int | None = None,
    file_mode: int | None = None,
    permission_overrides: Mapping[str, object] | None = None,
) -> list[Path]:
    r"""Deploy default configuration to specified target layers.

    Users need to initialize configuration files in standard locations
    (application, host, or user config directories) without manually
    copying files or knowing platform-specific paths. Uses
    lib_layered_config.deploy_config() to copy the bundled defaultconfig.toml
    to requested target layers (app, host, user).

    Args:
        targets: Sequence of DeployTarget enum values specifying target layers.
            Valid values: DeployTarget.APP, DeployTarget.HOST, DeployTarget.USER.
            Multiple targets can be specified to deploy to several locations at once.
        force: If True, overwrite existing configuration files. If False (default),
            skip files that already exist.
        profile: Optional profile name for environment isolation. When specified,
            configuration is deployed to profile-specific subdirectories
            (e.g., ~/.config/slug/profile/<name>/config.toml).
        set_permissions: True sets Unix modes on the files and directories written, False
            leaves them to the umask, None (default) lets lib_layered_config follow the
            configured ``[lib_layered_config.default_permissions].enabled`` (on when unset).
            Each mode not given explicitly comes from that section for the target's layer,
            else the built-in one (755/644 for app/host, 700/600 for user). lib_layered_config
            reads the section itself, from the app, host and user files this call does not
            target (with or without ``force``) and the environment - never from ``.env``.
        dir_mode: Directory mode for every target (octal integer, e.g., 0o750), overriding
            the configured and built-in ones.
        file_mode: File mode for every target (octal integer, e.g., 0o640), overriding
            the configured and built-in ones.
        permission_overrides: Runtime values for keys of
            ``[lib_layered_config.default_permissions]`` by setting name
            (``{"user_file": "0o640"}``), laid over lib_layered_config's own read of the
            section and validated like configured values.

    Returns:
        List of paths where configuration files were created or would be created.
        Empty list if all target files already exist and force=False.

    Raises:
        PermissionError: When deploying to app/host without sufficient privileges.
        ValueError: When invalid target names are provided.
        DeployModeError: A mode is unsafe, or one was given with ``set_permissions=False``.
        DeployPermissionsError: The permission settings cannot be read or are invalid, or a
            ``permission_overrides`` value is refused; nothing has been written.

    Side Effects:
        Creates configuration files in these directories:
        - app: System-wide application config (requires privileges)
        - host: System-wide host config (requires privileges)
        - user: User-specific config (current user's home directory)

    Note:
        Paths (without profile):
        - app: /etc/xdg/{slug}/config.toml
        - host: /etc/xdg/{slug}/hosts/{hostname}.toml
        - user: ~/.config/{slug}/config.toml

        Paths (with profile='production'):
        - user: ~/.config/{slug}/profile/production/config.toml
        - host: /etc/xdg/{slug}/profile/production/hosts/{hostname}.toml
        - etc.
    """
    if profile is not None:
        validate_profile(profile)

    # Convert enum values to strings for lib_layered_config
    target_strings = [t.value for t in targets]

    with tempfile.TemporaryDirectory(prefix="soundtouch-watchdog-deploy-") as scratch:
        results = deploy_config(
            source=_example_source(get_default_config_path(), Path(scratch)),
            vendor=__init__conf__.LAYEREDCONF_VENDOR,
            app=__init__conf__.LAYEREDCONF_APP,
            slug=__init__conf__.LAYEREDCONF_SLUG,
            profile=profile,
            targets=target_strings,
            force=force,
            set_permissions=set_permissions,
            dir_mode=dir_mode,
            file_mode=file_mode,
            permission_overrides=permission_overrides,
        )

    retire_former_companions(_companion_directories(results))
    # Extract paths where files were actually created or overwritten
    paths: list[Path] = []
    for result in results:
        if result.action in _DEPLOYED_ACTIONS:
            paths.append(result.destination)
        paths.extend(
            dot_d_result.destination
            for dot_d_result in result.dot_d_results
            if dot_d_result.action in _DEPLOYED_ACTIONS
        )
    return paths


def _companion_directories(results: Iterable[DeployResult]) -> list[Path]:
    """Every ``config.d`` this deploy wrote into or found its companions in."""
    return sorted({companion.destination.parent for result in results for companion in result.dot_d_results})


def retire_former_companions(directories: Iterable[Path]) -> None:
    """Remove each former companion that is still exactly as an earlier ``config-deploy`` wrote it.

    Each removal is logged; a former companion that differs (an owner edited it) is left in place
    and named in a warning, since a key uncommented in it still applies.

    Args:
        directories: The ``config.d`` directories of the layers just deployed.

    Raises:
        OSError: A former companion could not be read or removed.
    """
    for directory in directories:
        for name, digests in FORMER_COMPANIONS.items():
            _retire(directory / name, digests=digests)


def _retire(path: Path, *, digests: frozenset[str]) -> None:
    try:
        held = path.lstat()
    except FileNotFoundError:
        return
    if _is_a_former_form(path, held, digests=digests):
        path.unlink()
        logger.info(
            "config-deploy removed %s: an earlier release wrote it, unchanged since, and its settings now "
            "ship in the 6*-watchdog-*.toml companions",
            path,
        )
        return
    logger.warning(
        "config-deploy left %s in place: it is not as an earlier release wrote it, so a value you set there "
        "still applies. Move any such value to config.toml (hosts/<hostname>.toml for a host layer), "
        "then delete the file",
        path,
    )


def _is_a_former_form(path: Path, held: os.stat_result, *, digests: frozenset[str]) -> bool:
    # A link or anything but a regular file is no file config-deploy wrote; a file larger than any
    # form is not read whole to find that out.
    if not stat.S_ISREG(held.st_mode) or held.st_size > _FORMER_FORM_MAX_BYTES:
        return False
    return hashlib.sha256(path.read_bytes()).hexdigest() in digests


__all__ = [
    "FORMER_COMPANIONS",
    "commented_example",
    "deploy_configuration",
    "retire_former_companions",
]
