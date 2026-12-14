"""The unit's ``ProtectHome=tmpfs`` lets the configuration load; ``ProtectHome=yes`` would not.

The run user's home is under ``/home``. lib_layered_config looks for the user layer and the
platform ``.env`` under ``$XDG_CONFIG_HOME`` (else ``~/.config``) and refuses a location it cannot
check rather than reading it as absent. ``ProtectHome=yes`` makes ``/home`` impossible to enter, so
every command of the service would exit 78; ``ProtectHome=tmpfs`` mounts an empty ``/home``, so
the home is simply missing and the layer is skipped. The test builds what each value leaves the
service - a home at mode 000, or an empty ``/home`` without the user's directory - and runs the
real CLI in a subprocess against each. The unit's value is read from :func:`service_sandbox`, so
the shipped value is the one tested, and the ``yes`` arm proves the wall is really met.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
from conftest import runs_as_root

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.application.systemd_unit import RunIdentity, service_sandbox

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PREFIX = __init__conf__.LAYEREDCONF_SLUG.upper().replace("-", "_")
#: Long enough for a cold interpreter start on a slow CI runner; a hang fails with TimeoutExpired.
_TIMEOUT_S = 60

pytestmark = [
    pytest.mark.os_linux,
    pytest.mark.skipif(runs_as_root(), reason="root enters a mode-000 directory"),
]


def _unit_protect_home() -> str:
    sandbox = service_sandbox(RunIdentity(user="u", group="g"), state_directory_name="s")
    (value,) = (prop.value for prop in sandbox if prop.name == "ProtectHome")
    return value


def _home_as_the_service_sees_it(root: Path, protect_home: str) -> Path:
    """The run user's home under ``root`` as ``ProtectHome=<protect_home>`` leaves it."""
    homes = root / f"home-{protect_home}"
    homes.mkdir(exist_ok=True)
    if protect_home == "yes":
        homes.chmod(0o000)
    elif protect_home != "tmpfs":
        raise AssertionError(f"no model of ProtectHome={protect_home}")
    return homes / "soundtouch-watchdog"


def _config_section(root: Path, *, home: Path) -> subprocess.CompletedProcess[str]:
    """``config --section watchdog`` with ``home`` as HOME, the app layer under ``root``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith((PREFIX, "LOG_", "LIB_LAYERED_CONFIG"))}
    env.pop("XDG_CONFIG_HOME", None)
    env["HOME"] = str(home)
    env["LIB_LAYERED_CONFIG_ETC"] = str(root / "etc")
    return subprocess.run(
        [sys.executable, "-m", "soundtouch_watchdog", "config", "--section", "watchdog"],
        cwd=root / "work",
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=_TIMEOUT_S,
    )


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Path]:
    (tmp_path / "work").mkdir()
    try:
        yield tmp_path
    finally:
        walled = tmp_path / "home-yes"
        if walled.exists():
            walled.chmod(0o700)


def test_the_units_protecthome_value_lets_the_configuration_load(root: Path) -> None:
    walled = _config_section(root, home=_home_as_the_service_sees_it(root, "yes"))
    shipped = _config_section(root, home=_home_as_the_service_sees_it(root, _unit_protect_home()))

    refusal = walled.stderr + walled.stdout
    assert walled.returncode == 78, refusal
    assert "cannot be read: Permission denied" in refusal
    assert str(root / "home-yes") in refusal
    assert shipped.returncode == 0, shipped.stderr
    assert "[watchdog]" in shipped.stdout
