"""config-deploy's config.d companions: every value commented out, so config.toml decides.

lib_layered_config merges a layer's ``config.d/*.toml`` AFTER its ``config.toml``. Deployed with
active values, each companion would shadow the owner's edit of config.toml with the shipped
default (a required key read as "not set", a tuning key silently ignored). So every deployed
companion carries each key as a commented example, and only the packaged default layer keeps
the active values. Each test here deploys for real, into a scratch layer root.
"""

from __future__ import annotations

import logging
import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from lib_layered_config import Config
from lib_layered_config.domain.deploy_permissions import deploy_permissions_from_config

from soundtouch_watchdog.adapters.config.deploy import commented_example, deploy_configuration
from soundtouch_watchdog.adapters.config.loader import get_default_config_path
from soundtouch_watchdog.composition import build_production
from soundtouch_watchdog.domain.enums import DeployTarget

_PREFIX = "SOUNDTOUCH_WATCHDOG___"
_APP_ROOT_VARIABLES = ("LIB_LAYERED_CONFIG_ETC",)
_USER_ROOT_VARIABLES = ("XDG_CONFIG_HOME",)
_COMPANIONS = sorted(path.name for path in get_default_config_path().with_suffix(".d").glob("*.toml"))


def _leaves(table: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for key, value in table.items():
        if isinstance(value, Mapping):
            found.extend(f"{key}.{leaf}" for leaf in _leaves(cast("Mapping[str, Any]", value)))
        else:
            found.append(key)
    return found


@pytest.fixture
def app_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in [name for name in os.environ if name.startswith(_PREFIX)]:
        monkeypatch.delenv(name)
    root = tmp_path / "app-root"
    for variable in _APP_ROOT_VARIABLES:
        monkeypatch.setenv(variable, str(root))
    for variable in _USER_ROOT_VARIABLES:
        monkeypatch.setenv(variable, str(tmp_path / "user-root"))
    return root


def test_the_shipped_companions_are_found() -> None:
    # Control: an empty list would make every check below pass on nothing.
    assert _COMPANIONS == [
        "40-layered-config.toml",
        "50-mail.toml",
        "60-watchdog-site.toml",
        "61-watchdog-intervals.toml",
        "62-watchdog-timeouts.toml",
        "63-watchdog-alerting.toml",
        "64-watchdog-messages.toml",
        "65-watchdog-notifiers.toml",
        "66-watchdog-repair.toml",
        "67-watchdog-service-manager.toml",
        "68-watchdog-reachability.toml",
        "69-watchdog-api.toml",
        "90-logging.toml",
    ]


@pytest.mark.parametrize("name", _COMPANIONS)
def test_a_commented_companion_holds_every_key_as_an_example_and_no_value(name: str) -> None:
    text = (get_default_config_path().with_suffix(".d") / name).read_text(encoding="utf-8")
    active = _leaves(tomllib.loads(text))
    assert active, "control: the packaged companion sets values"
    commented = commented_example(text)
    assert _leaves(tomllib.loads(commented)) == []
    for line in text.splitlines():
        if line and not line.startswith(("#", "[")):
            assert f"# {line}" in commented.splitlines()


def test_a_value_left_active_by_the_commenting_is_refused() -> None:
    # A value spread over several lines cannot be commented out line by line safely: refused
    # rather than deployed half active.
    with pytest.raises(ValueError, match="line by line"):
        commented_example("[t]\nlist = [\n  [1, 2],\n]\n")


def test_deployed_companions_set_nothing_so_config_toml_decides(app_root: Path) -> None:
    deployed = deploy_configuration(targets=[DeployTarget.APP], set_permissions=False)
    companions = [path for path in deployed if path.parent.name == "config.d"]
    assert sorted(path.name for path in companions) == _COMPANIONS
    for path in companions:
        assert _leaves(tomllib.loads(path.read_text(encoding="utf-8"))) == [], path
    config_toml = next(path for path in deployed if path.name == "config.toml")
    config_toml.write_text(
        '[watchdog]\nservice_url = "http://192.0.2.10:8000"\n\n'
        '[watchdog.ntfy]\ntopic = "probe-topic"\n\n[watchdog.thresholds]\nunreachable = 24\n',
        encoding="utf-8",
    )
    dotenv = app_root.parent / "empty.env"
    dotenv.write_text("", encoding="utf-8")
    loaded = build_production().get_config(dotenv_path=str(dotenv)).as_dict()["watchdog"]
    assert loaded["service_url"] == "http://192.0.2.10:8000"
    assert loaded["ntfy"]["topic"] == "probe-topic"
    assert loaded["thresholds"]["unreachable"] == 24


def test_a_second_deploy_finds_its_own_companions_unchanged(app_root: Path) -> None:
    assert deploy_configuration(targets=[DeployTarget.APP], set_permissions=False)
    assert deploy_configuration(targets=[DeployTarget.APP], set_permissions=False) == []
    assert deploy_configuration(targets=[DeployTarget.APP], set_permissions=False, force=True) == []
    leftovers = [path.name for path in app_root.rglob("*") if path.is_file() and not path.name.endswith(".toml")]
    assert leftovers == []


FORMER = Path(__file__).parent / "fixtures" / "former_companions"
#: The commented 60-watchdog.toml config-deploy wrote, one fixture per release that shipped it.
FORMER_FORMS = sorted(FORMER.glob("60-watchdog-*.toml"))


def _deployed_config_d(app_root: Path) -> Path:
    deployed = deploy_configuration(targets=[DeployTarget.APP], set_permissions=False)
    return next(path.parent for path in deployed if path.parent.name == "config.d")


def test_every_release_that_shipped_one_watchdog_file_has_a_former_form_fixture() -> None:
    # Control: the tests below would pass on no fixture at all.
    assert [path.name for path in FORMER_FORMS] == ["60-watchdog-0.1.0.toml", "60-watchdog-0.1.1.toml"]


@pytest.mark.parametrize("former", FORMER_FORMS, ids=lambda path: path.stem)
def test_an_unchanged_file_an_earlier_release_deployed_is_removed(
    app_root: Path, former: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # It sets nothing (every value commented out), and its tables now ship in 60-66: left in place,
    # it would only repeat them.
    config_d = _deployed_config_d(app_root)
    old = config_d / "60-watchdog.toml"
    old.write_bytes(former.read_bytes())
    with caplog.at_level(logging.INFO):
        deploy_configuration(targets=[DeployTarget.APP], set_permissions=False)
    assert not old.exists()
    assert (config_d / "60-watchdog-site.toml").is_file(), "control: the deploy kept its own files"
    assert any("removed" in record.getMessage() and str(old) in record.getMessage() for record in caplog.records)


def test_an_edited_file_an_earlier_release_deployed_stays_and_is_named_in_a_warning(
    app_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # An owner who uncommented a key there still has it applied (the tables kept their names): only
    # the owner may move it, so the file stays, byte for byte.
    config_d = _deployed_config_d(app_root)
    old = config_d / "60-watchdog.toml"
    edited = FORMER_FORMS[-1].read_text(encoding="utf-8").replace("# site_pass_s = 600", "site_pass_s = 900", 1)
    assert edited != FORMER_FORMS[-1].read_text(encoding="utf-8"), "control: the edit applied"
    old.write_text(edited, encoding="utf-8")
    before = old.read_bytes()
    with caplog.at_level(logging.INFO):
        deploy_configuration(targets=[DeployTarget.APP], set_permissions=False)
    assert old.read_bytes() == before
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert any(str(old) in message and "config.toml" in message for message in warnings), warnings


def test_a_deploy_that_finds_no_former_file_removes_and_warns_nothing(
    app_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        _deployed_config_d(app_root)
    assert not [record for record in caplog.records if "60-watchdog.toml" in record.getMessage()]


def test_the_packaged_deploy_modes_are_the_library_s_own_defaults() -> None:
    # The deploy reads its default modes from the commented companions it ships, which set none,
    # so the library's defaults apply: the packaged ones must say the same, or they would be lost.
    text = (get_default_config_path().with_suffix(".d") / "40-layered-config.toml").read_text(encoding="utf-8")
    packaged = deploy_permissions_from_config(Config(tomllib.loads(text), {}), overrides=None)
    assert packaged == deploy_permissions_from_config(Config({}, {}), overrides=None)
