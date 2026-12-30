"""Invariants the compose example at ``docs/examples/compose.yaml`` must hold.

It is the non-systemd route install-service's INSTALL.md section points at: one service running
`uvx soundtouch-watchdog==<pinned version> serve` on the uv-maintained image (design correction 8,
docs/plans/2026-09-27-soundtouch-watchdog-implementation.md), since stock python slim images have
no uv, plus ``compose.prerelease.yaml``, the optional override that runs a locally built wheel
of an unreleased checkout. These tests never start a container (the brief forbids it): they load
the YAML and check its shape, and replay INSTALL.md's deployment-directory steps with
`docker compose config` for real only when docker is installed here.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TextIO, cast

import pytest
from ruamel.yaml import YAML

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, serve_stop_latency_s
from soundtouch_watchdog.adapters.systemd import run_command
from soundtouch_watchdog.application.pass_guard import SiteWaves
from soundtouch_watchdog.application.systemd_unit import timeout_stop_s

if TYPE_CHECKING:
    from soundtouch_watchdog.application.install_ports import CommandResult


class _SafeYamlLoader(Protocol):
    """ruamel.yaml's ``YAML.load`` is typed ``(stream: Unknown) -> Any`` (no stub narrows it for
    ``typ="safe"``): this is the typed facade pyright checks against instead, cast onto the real
    loader once below, so the actual member access is fully typed rather than suppressed."""

    def load(self, stream: TextIO) -> object: ...


_ROOT = Path(__file__).resolve().parent.parent
_EXAMPLES = _ROOT / "docs" / "examples"
_COMPOSE_PATH = _EXAMPLES / "compose.yaml"
_PRERELEASE_PATH = _EXAMPLES / "compose.prerelease.yaml"
_ENV_EXAMPLE_PATH = _EXAMPLES / "soundtouch-watchdog.env.example"
_INSTALL_PATH = _ROOT / "INSTALL.md"
_WHEEL_NAME = f"soundtouch_watchdog-{__init__conf__.version}-py3-none-any.whl"

#: A versioned uv image on Python 3.15 / Debian trixie slim, fixed by its digest.
_PINNED_IMAGE = re.compile(r"ghcr\.io/astral-sh/uv:\d+\.\d+\.\d+-python3\.15-trixie-slim@sha256:[0-9a-f]{64}")

#: Substrings that would mean a secret-shaped value leaked into the compose file's own text,
#: rather than being left to env_file / compose secrets as documented.
_SECRET_LOOKING_KEYS = re.compile(r"(password|token|secret)", re.IGNORECASE)

#: The per-package exclude-newer compose.yaml gives soundtouch-watchdog's own pin (far enough in
#: the future that this exact pin never falls foul of it); raise the `exclude-newer` key in
#: compose.yaml's `uv_resolution` config instead for a dependency, as the file's own comments say.
_PACKAGE_EXCLUDE_NEWER = "2099-01-01T00:00:00Z"


def _load_yaml(path: Path) -> dict[str, Any]:
    yaml = cast("_SafeYamlLoader", YAML(typ="safe"))
    with path.open(encoding="utf-8") as handle:
        data = yaml.load(handle)
    assert isinstance(data, dict)
    return cast("dict[str, Any]", data)


def _service(path: Path = _COMPOSE_PATH) -> dict[str, Any]:
    services = cast("dict[str, Any]", _load_yaml(path)["services"])
    assert list(services) == ["soundtouch-watchdog"]
    service = services["soundtouch-watchdog"]
    assert isinstance(service, dict)
    return cast("dict[str, Any]", service)


def _uv_resolution_config() -> dict[str, Any]:
    """The top-level ``configs.uv_resolution`` entry: the single uv.toml content every uv/uvx
    invocation in the container reads (so ``command:`` and a later ``docker compose exec ... uvx``
    resolve alike), parsed as the real uv.toml schema, not as plain YAML data."""
    top_level = cast("dict[str, Any]", _load_yaml(_COMPOSE_PATH)["configs"])
    entry = cast("dict[str, Any]", top_level["uv_resolution"])
    content = cast("str", entry["content"])
    return tomllib.loads(content)


@pytest.mark.os_agnostic
def test_the_image_names_a_uv_version_and_is_fixed_by_its_digest() -> None:
    image = _service()["image"]

    assert _PINNED_IMAGE.fullmatch(image), f"not a versioned trixie uv image with a digest: {image!r}"


@pytest.mark.os_agnostic
def test_the_volume_chown_step_uses_the_service_s_own_image() -> None:
    """The header's one-off chown runs the image the service runs, so it pulls nothing else."""
    image = _service()["image"]
    text = _COMPOSE_PATH.read_text(encoding="utf-8")

    assert f"#     {image} \\\n#     chown -R 10001:10001 /state /cache" in text


@pytest.mark.os_agnostic
def test_the_package_version_is_pinned_exactly_to_this_release() -> None:
    """A floating spec (no pin, '>=', '@latest') would let a restart silently upgrade; the pin is
    the version this checkout builds, so a version bump that forgets the example fails here. No
    uv resolution flag rides along on the command: that lives in the uv_resolution config instead
    (see test_every_uv_invocation_shares_one_resolution_config), so command: carries only what is
    specific to this one invocation."""
    command = _service()["command"]

    assert command == ["uvx", f"soundtouch-watchdog=={__init__conf__.version}", "serve"]


@pytest.mark.os_agnostic
def test_every_uv_invocation_shares_one_resolution_config() -> None:
    """UV_CONFIG_FILE in environment:, the service's configs: target, and the top-level configs:
    source must all name the same file, so command: above and a later `docker compose exec ...
    uvx ...` (INSTALL.md, "Route B") read identical resolution settings. In an earlier shape only
    command: carried the soundtouch-watchdog exemption, and an exec line without it failed."""
    service = _service()
    mounts = cast("list[dict[str, Any]]", service["configs"])

    assert len(mounts) == 1
    assert mounts[0]["source"] == "uv_resolution"
    assert service["environment"]["UV_CONFIG_FILE"] == mounts[0]["target"]

    top_level = cast("dict[str, Any]", _load_yaml(_COMPOSE_PATH)["configs"])
    assert set(top_level) == {"uv_resolution"}


@pytest.mark.os_agnostic
def test_the_package_pin_is_exempt_from_the_dependency_resolution_instant() -> None:
    """Without this, every compose.yaml is unresolvable from the moment it is written: its own
    pin is always older than exclude-newer's instant, since it is written before its own upload
    (probed: uvx filters an exact pin to exclude-newer too, and
    UV_EXCLUDE_NEWER_PACKAGE is not read from the environment, so this must be a config-file or
    CLI-flag exclude-newer-package key)."""
    resolution = _uv_resolution_config()

    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", _PACKAGE_EXCLUDE_NEWER), _PACKAGE_EXCLUDE_NEWER
    assert resolution["exclude-newer-package"]["soundtouch-watchdog"] == _PACKAGE_EXCLUDE_NEWER
    assert resolution["exclude-newer"] < _PACKAGE_EXCLUDE_NEWER


@pytest.mark.os_agnostic
def test_the_prerelease_override_runs_the_wheel_this_checkout_builds() -> None:
    service = _service(_PRERELEASE_PATH)

    assert service["command"] == ["uvx", "--from", f"/wheels/{_WHEEL_NAME}", "soundtouch-watchdog", "serve"]
    assert service["volumes"] == ["./wheels:/wheels:ro"]


@pytest.mark.os_agnostic
def test_install_md_s_documented_self_check_uses_the_same_uvx_invocation_as_command() -> None:
    """An earlier doc revision ran this through `uvx` with no
    resolution flag while only compose.yaml's command: carried the soundtouch-watchdog exemption,
    so the exec line filtered the pin and failed. Now that every uv call in the container shares
    one config (test_every_uv_invocation_shares_one_resolution_config), this line needs no flag of
    its own; pin its exact shape so a flag re-added here (or dropped from command:) is caught."""
    text = _INSTALL_PATH.read_text(encoding="utf-8")
    command = _service()["command"]

    assert f"uvx {command[1]} self-check" in text
    line = next(line for line in text.splitlines() if "compose exec soundtouch-watchdog uvx" in line)
    assert line.strip() == f"sudo docker compose exec soundtouch-watchdog uvx {command[1]} self-check"


#: Matches the "Needs [Docker] Compose vX.Y.Z or newer" sentence, wherever it is written and
#: however it is wrapped (a markdown line break, or a comment's "# " continuation, between words).
_COMPOSE_MINIMUM = re.compile(r"Needs(?:[\s#]+Docker)?[\s#]+Compose[\s#]+v(\d+\.\d+\.\d+)[\s#]+or[\s#]+newer")


#: A fenced ```bash code block's body, across the common ``\n`` line ending.
_BASH_BLOCK = re.compile(r"```bash\n(.*?)```", re.DOTALL)

#: Any fenced code block regardless of language tag (```bash, ```text, ```toml, ...), stripped
#: before scanning prose for inline spans: a bare ``` fence left in place would throw off the
#: single- and double-backtick pairing below for everything that follows it in the document.
_ANY_FENCED_BLOCK = re.compile(r"```.*?```", re.DOTALL)

#: A CommonMark double-backtick code span (`` `content with a backtick` ``), stripped before the
#: single-backtick scan for the same reason: left in place, its own backticks desynchronise the
#: single-backtick pairing for the rest of the document.
_DOUBLE_BACKTICK_SPAN = re.compile(r"``.*?``", re.DOTALL)

#: A single-backtick inline code span in prose, tolerating the markdown line wraps the longer
#: `docker compose ... up` commands get here (re.DOTALL).
_INLINE_CODE_SPAN = re.compile(r"`([^`]+)`", re.DOTALL)

#: An inline span names a `docker compose ... up` instruction, as opposed to the bare `up -d`
#: this guard must NOT flag (the counter-example prose contrasts it with), when it names both
#: `compose` and the `up` subcommand; a span is a command by what it IS, not by its line number.
_COMPOSE_UP_IN_SPAN = re.compile(r"\bcompose\b.*\bup\b", re.DOTALL)


def _prose_inline_spans(text: str) -> list[str]:
    """Inline code spans outside any fenced code block, with double-backtick spans stripped
    first so they cannot desynchronise the single-backtick pairing (see the patterns above)."""
    prose = _ANY_FENCED_BLOCK.sub(" ", text)
    prose = _DOUBLE_BACKTICK_SPAN.sub(" ", prose)
    return _INLINE_CODE_SPAN.findall(prose)


def _documented_compose_ups(install_text: str, prerelease_text: str) -> list[str]:
    """Every `docker compose ... up` an owner is told to run: fenced ```bash lines and the
    prerelease override's own comment, matched by what the line IS (it names `compose` and the
    `up` subcommand), so `up --detach` is caught as well as `up -d`."""
    fenced = [line for block in _BASH_BLOCK.findall(install_text) for line in block.splitlines()]
    return [line for line in [*fenced, *prerelease_text.splitlines()] if _COMPOSE_UP_IN_SPAN.search(line)]


def _compose_ups_in_prose(install_text: str) -> list[str]:
    """Inline code spans in prose that name a `docker compose ... up` command: none may exist."""
    return [span for span in _prose_inline_spans(install_text) if _COMPOSE_UP_IN_SPAN.search(span)]


@pytest.mark.os_agnostic
def test_every_documented_up_d_command_carries_force_recreate() -> None:
    """On the stated Compose minimum (v2.23.1), Compose does not hash the uv_resolution config's
    inline content the way it hashes an environment: value, so a plain `up -d` run after editing
    it (or the prerelease override's wheel) keeps the existing container and its old content;
    only `--force-recreate` applies the edit, whether the container is running or already
    restart-looping. Every such command lives in a fenced ```bash block (or the prerelease
    override's own comment), where an owner copies it whole: an inline span in prose wraps
    mid-command and is itself a failure here, so a stray backtick that empties the prose scan
    cannot hide one. The bare `up -d` counter-example the prose uses for contrast names no
    `compose`, so it is not mistaken for a step to run."""
    install_text = _INSTALL_PATH.read_text(encoding="utf-8")
    prerelease_text = _PRERELEASE_PATH.read_text(encoding="utf-8")

    assert _compose_ups_in_prose(install_text) == []
    commands = _documented_compose_ups(install_text, prerelease_text)
    assert commands, "no documented compose up command found; this guard would pass vacuously"
    missing = [line for line in commands if "--force-recreate" not in line]
    assert missing == []


@pytest.mark.os_agnostic
def test_the_compose_up_guard_finds_a_planted_detach_line_and_a_planted_prose_span() -> None:
    planted = "Run it:\n\n```bash\nsudo docker compose up --detach\n```\n\nor `sudo docker compose\nup -d`.\n"

    assert _documented_compose_ups(planted, "") == ["sudo docker compose up --detach"]
    assert _compose_ups_in_prose(planted) == ["sudo docker compose\nup -d"]


@pytest.mark.os_agnostic
def test_the_compose_minimum_is_found_when_a_line_break_splits_it() -> None:
    planted = "Needs Docker\nCompose v9.9.9 or\nnewer.\n# Needs Compose\n# v8.8.8 or newer\n"

    assert _COMPOSE_MINIMUM.findall(planted) == ["9.9.9", "8.8.8"]


@pytest.mark.os_agnostic
def test_install_md_states_the_same_compose_minimum_as_compose_yaml() -> None:
    """The minimum Compose version compose.yaml's inline `configs:`
    content needs was stated only in compose.yaml's own header comment, not where an owner
    following INSTALL.md's Route B meets it, so an older Compose's opaque exit-15 error was the
    only way to learn it. One source of the number, pinned by this test, prevents them diverging
    again rather than merely fixing today's gap. Every stated minimum is checked, not only the
    first: a second, different minimum added later in
    either file would otherwise diverge from the first unnoticed."""
    compose_text = _COMPOSE_PATH.read_text(encoding="utf-8")
    install_text = _INSTALL_PATH.read_text(encoding="utf-8")

    compose_versions = _COMPOSE_MINIMUM.findall(compose_text)
    install_versions = _COMPOSE_MINIMUM.findall(install_text)
    assert compose_versions, "compose.yaml no longer states a Compose minimum"
    assert install_versions, "INSTALL.md no longer states a Compose minimum"

    all_versions = set(compose_versions) | set(install_versions)
    assert all_versions == {compose_versions[0]}, (compose_versions, install_versions)


@pytest.mark.os_agnostic
def test_install_md_names_only_this_release_s_version_and_wheel() -> None:
    text = _INSTALL_PATH.read_text(encoding="utf-8")
    pins = set(re.findall(r"soundtouch-watchdog==(\S+?)[\s`]", text))
    wheels = set(re.findall(r"soundtouch_watchdog-\S+?-py3-none-any\.whl", text))

    assert pins == {__init__conf__.version}
    assert wheels == {_WHEEL_NAME}


@pytest.mark.os_agnostic
def test_dependency_resolution_is_bounded_by_an_rfc3339_instant() -> None:
    value = _uv_resolution_config()["exclude-newer"]

    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value), value


#: An instant before every dependency floor's upload: the control a resolution there must fail.
_BEFORE_EVERY_FLOOR = "2020-01-01T00:00:00Z"


def _resolve_floors_at(instant: str, *, python: str, output: Path) -> CommandResult:
    """``uv pip compile`` of pyproject.toml's dependencies as PyPI served them at ``instant``."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.fail("uv is not on PATH: this check cannot run, which is not the same as passing")
    argv = [uv, "pip", "compile", "--no-config", "--quiet", str(_ROOT / "pyproject.toml")]
    argv += ["--python-version", python, "--exclude-newer", instant, "--output-file", str(output)]
    return run_command(argv, timeout_s=120)


@pytest.mark.integration
@pytest.mark.os_agnostic
def test_every_dependency_floor_is_resolvable_at_the_compose_resolution_instant(tmp_path: Path) -> None:
    """A raised floor newer than ``exclude-newer`` makes the container restart-loop on uv's
    "only <pkg><=<version> is available"; resolve the floors the way the container does (the
    image's Python, that instant, no other uv config) and require a solution. Needs PyPI."""
    _assert_floors_resolve_at_the_compose_instant(tmp_path)


def _dependencies(pyproject_text: str) -> list[str]:
    """``[project].dependencies`` of a pyproject.toml text, in file order."""
    return [str(item) for item in tomllib.loads(pyproject_text)["project"]["dependencies"]]


#: Where the compose example sits in a checkout, as git names the path.
_COMPOSE_GIT_PATH = "docs/examples/compose.yaml"

#: The text of the one uv.toml line that sets the instant. git log -G matches a commit whose diff
#: adds or removes such a line, so a commit that only rewords compose.yaml's comments (which name
#: `exclude-newer` too, but never with ` = "` after it) does not count as moving the instant.
_INSTANT_LINE = 'exclude-newer = "'


def _git(git: str, root: Path, *args: str) -> CommandResult:
    """Run git in ``root``, with every GIT_ variable dropped: a push from a linked worktree exports
    GIT_DIR to its hooks, which would point this read at another repository."""
    return run_command([git, "-C", str(root), *args], drop_env_prefixes=("GIT_",), timeout_s=120)


def _instant_in(compose_text: str) -> str | None:
    """The ``exclude-newer`` instant a compose.yaml text sets, or None when it sets none."""
    match = re.search(r'^\s*exclude-newer = "([^"]*)"', compose_text, flags=re.MULTILINE)
    return match.group(1) if match else None


def _floor_check_reason(git: str, root: Path) -> str | None:
    """Why this run must resolve the floors at the compose instant, or None when nothing moved.

    The floors were last proven against the instant by whoever moved it, so the baseline is the
    commit that last changed the instant line, not HEAD: a floor raise committed without moving the
    instant leaves HEAD and the working tree equal while the example no longer resolves.
    """
    instant_commit = _git(git, root, "log", "-1", "--format=%H", f"-G{_INSTANT_LINE}", "--", _COMPOSE_GIT_PATH)
    assert instant_commit.returncode == 0, instant_commit.stderr
    sha = instant_commit.stdout.strip()
    if not sha:
        return "no commit sets the compose instant"
    baseline = _git(git, root, "show", f"{sha}:pyproject.toml")
    assert baseline.returncode == 0, baseline.stderr
    working = (root / "pyproject.toml").read_text(encoding="utf-8")
    if _dependencies(baseline.stdout) != _dependencies(working):
        return f"dependencies changed since {sha[:12]} set the compose instant"
    committed_compose = _git(git, root, "show", f"HEAD:{_COMPOSE_GIT_PATH}")
    assert committed_compose.returncode == 0, committed_compose.stderr
    working_compose = (root / _COMPOSE_GIT_PATH).read_text(encoding="utf-8")
    if _instant_in(committed_compose.stdout) != _instant_in(working_compose):
        return "the compose instant changed in the working tree"
    return None


_FIXTURE_COMPOSE = """\
configs:
  uv_resolution:
    content: |
      exclude-newer = "{instant}"

      [exclude-newer-package]
      soundtouch-watchdog = "2099-01-01T00:00:00Z"
"""

_FIXTURE_PYPROJECT = """\
[project]
name = "fixture"
version = "0.0.0"
dependencies = ["somepkg>={floor}"]
"""


class _FixtureRepo:
    """A throwaway git repository holding only the two files the floor check reads."""

    def __init__(self, root: Path, git: str) -> None:
        self.root = root
        self.git = git
        root.mkdir(parents=True)
        self._run("init", "-q")

    def _run(self, *args: str) -> CommandResult:
        identity = ["-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false"]
        # Every GIT_ variable dropped, as _git does: a push from a linked worktree exports GIT_DIR.
        result = run_command(
            [self.git, "-C", str(self.root), *identity, *args], drop_env_prefixes=("GIT_",), timeout_s=120
        )
        assert result.returncode == 0, result.stderr
        return result

    def write(self, *, floor: str | None = None, instant: str | None = None, compose_comment: str = "") -> None:
        if floor is not None:
            (self.root / "pyproject.toml").write_text(_FIXTURE_PYPROJECT.format(floor=floor), encoding="utf-8")
        if instant is not None or compose_comment:
            compose = self.root / "docs" / "examples" / "compose.yaml"
            compose.parent.mkdir(parents=True, exist_ok=True)
            current = instant if instant is not None else self.compose_instant()
            compose.write_text(compose_comment + _FIXTURE_COMPOSE.format(instant=current), encoding="utf-8")

    def compose_instant(self) -> str:
        text = (self.root / "docs" / "examples" / "compose.yaml").read_text(encoding="utf-8")
        match = re.search(r'exclude-newer = "([^"]+)"', text)
        assert match is not None
        return match.group(1)

    def head(self) -> str:
        return self._run("rev-parse", "HEAD").stdout.strip()

    def commit(self, message: str) -> str:
        self._run("add", "-A")
        self._run("commit", "-q", "-m", message)
        return self.head()


@pytest.fixture
def fixture_repo(tmp_path: Path) -> _FixtureRepo:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    repo = _FixtureRepo(tmp_path / "repo", git)
    repo.write(floor="1.0", instant="2026-01-01T00:00:00Z")
    repo.commit("instant and floors")
    return repo


@pytest.mark.os_agnostic
def test_a_floor_raise_committed_without_moving_the_instant_still_calls_for_the_floor_check(
    fixture_repo: _FixtureRepo,
) -> None:
    """The case a HEAD comparison misses: the raise is committed, so HEAD matches the working tree."""
    instant_commit = fixture_repo.head()
    fixture_repo.write(floor="2.0")
    fixture_repo.commit("raise the floor, forget the instant")

    reason = _floor_check_reason(fixture_repo.git, fixture_repo.root)

    assert reason is not None
    assert f"dependencies changed since {instant_commit[:12]}" in reason


@pytest.mark.os_agnostic
def test_a_comment_edit_in_the_compose_file_does_not_count_as_moving_the_instant(
    fixture_repo: _FixtureRepo,
) -> None:
    fixture_repo.write(floor="2.0")
    fixture_repo.commit("raise the floor")
    fixture_repo.write(compose_comment="# a reworded comment\n")
    fixture_repo.commit("touch the compose file, not its instant")

    reason = _floor_check_reason(fixture_repo.git, fixture_repo.root)

    assert reason is not None
    assert "dependencies changed since" in reason


@pytest.mark.os_agnostic
def test_an_uncommitted_floor_raise_calls_for_the_floor_check(fixture_repo: _FixtureRepo) -> None:
    fixture_repo.write(floor="2.0")

    reason = _floor_check_reason(fixture_repo.git, fixture_repo.root)

    assert reason is not None
    assert "dependencies changed since" in reason


@pytest.mark.os_agnostic
def test_an_uncommitted_instant_move_calls_for_the_floor_check(fixture_repo: _FixtureRepo) -> None:
    fixture_repo.write(instant="2025-01-01T00:00:00Z")

    reason = _floor_check_reason(fixture_repo.git, fixture_repo.root)

    assert reason is not None
    assert "instant changed in the working tree" in reason


@pytest.mark.os_agnostic
def test_a_floor_raise_committed_with_its_own_instant_move_needs_no_floor_check(fixture_repo: _FixtureRepo) -> None:
    fixture_repo.write(floor="2.0", instant="2026-06-01T00:00:00Z")
    fixture_repo.commit("raise the floor and move the instant")

    assert _floor_check_reason(fixture_repo.git, fixture_repo.root) is None


@pytest.mark.os_agnostic
def test_nothing_moved_since_the_instant_was_set_needs_no_floor_check(fixture_repo: _FixtureRepo) -> None:
    (fixture_repo.root / "unrelated.txt").write_text("x\n", encoding="utf-8")
    fixture_repo.commit("unrelated change")

    assert _floor_check_reason(fixture_repo.git, fixture_repo.root) is None


@pytest.mark.os_agnostic
def test_a_compose_instant_no_commit_ever_set_calls_for_the_floor_check(tmp_path: Path) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    repo = _FixtureRepo(tmp_path / "repo", git)
    repo.write(floor="1.0")
    repo.commit("floors only")
    repo.write(instant="2026-01-01T00:00:00Z")

    reason = _floor_check_reason(repo.git, repo.root)

    assert reason is not None
    assert "no commit sets the compose instant" in reason


@pytest.mark.local_only
@pytest.mark.os_agnostic
def test_a_dependency_floor_changed_since_the_compose_instant_moved_is_resolvable_at_it(
    tmp_path: Path,
) -> None:
    """``make test`` raises floors itself (bmk's update_deps stage runs before pytest), while the
    check above runs only in ``make testintegration``; so whenever the dependencies differ from the
    commit that last moved the compose instant, or the instant itself was edited, run the same check
    here. A floor raise committed on its own still trips it. Needs PyPI then."""
    git = shutil.which("git")
    if git is None or not (_ROOT / ".git").exists():
        pytest.skip("not a git checkout with git installed")
    if _floor_check_reason(git, _ROOT) is None:
        pytest.skip("neither the floors nor the compose instant moved since the instant was set")

    _assert_floors_resolve_at_the_compose_instant(tmp_path)


def _assert_floors_resolve_at_the_compose_instant(tmp_path: Path) -> None:
    """Resolve pyproject.toml's floors at compose.yaml's instant and require a solution, plus a
    control at an instant before every floor that must find none, so the check can say no."""
    match = re.search(r"-python(\d+\.\d+)-", str(_service()["image"]))
    assert match is not None, "the image tag no longer names its Python version"
    python = match.group(1)
    instant = cast("str", _uv_resolution_config()["exclude-newer"])

    resolved = _resolve_floors_at(instant, python=python, output=tmp_path / "at-instant.txt")
    control = _resolve_floors_at(_BEFORE_EVERY_FLOOR, python=python, output=tmp_path / "control.txt")

    assert resolved.returncode == 0, (
        f"raise exclude-newer in docs/examples/compose.yaml past {instant}: {resolved.stderr.strip()}"
    )
    assert "==" in (tmp_path / "at-instant.txt").read_text(encoding="utf-8"), "resolved, but pinned nothing"
    assert control.returncode == 1, f"control: nothing resolves at {_BEFORE_EVERY_FLOOR}: {control.stderr.strip()}"


@pytest.mark.os_agnostic
def test_uv_s_cache_and_tool_directory_live_on_the_cache_volume() -> None:
    """A UID with no passwd entry gets HOME=/, where uv cannot create either default directory."""
    service = _service()
    cache_mounts = [v.split(":", 1)[1] for v in service["volumes"] if v.startswith("soundtouch-watchdog-uv-cache:")]
    environment = service["environment"]

    assert cache_mounts == [environment["UV_CACHE_DIR"]]
    assert environment["UV_TOOL_DIR"].startswith(environment["UV_CACHE_DIR"] + "/")


@pytest.mark.os_agnostic
def test_the_container_runs_as_a_non_root_user() -> None:
    user = _service()["user"]
    uid = user.split(":", 1)[0]
    assert uid not in {"0", "root"}


@pytest.mark.os_agnostic
def test_the_stop_grace_period_covers_the_stop_timeout_install_service_derives() -> None:
    """The bound is install-service's own: the unit's TimeoutStopSec at the default settings."""
    defaults = WatchdogSettings()
    bound = timeout_stop_s(
        serve_stop_latency_s(defaults, site=SiteWaves()), margin_s=defaults.service_manager.stop_margin_s
    )
    raw = _service()["stop_grace_period"]

    match = re.fullmatch(r"(\d+)s", str(raw))
    assert match is not None, f"expected a plain '<seconds>s' duration, got {raw!r}"
    assert int(match.group(1)) >= bound
    assert bound > math.ceil(serve_stop_latency_s(WatchdogSettings(), site=SiteWaves())), "the margin is counted"


@pytest.mark.os_agnostic
def test_no_value_in_the_compose_file_looks_like_an_inline_secret() -> None:
    """Secrets travel via env_file / compose secrets:, documented beside the service, never as a
    literal value in this file: this asserts both the environment block's KEYS and VALUES, and
    scans the whole rendered file as a control for a secret slipped in anywhere else."""
    service = _service()
    environment = service.get("environment", {})
    for key, value in environment.items():
        assert not _SECRET_LOOKING_KEYS.search(key), f"{key} looks like a secret-bearing setting"
        assert not _SECRET_LOOKING_KEYS.search(str(value)), f"{key}={value!r} looks like a secret value"

    assert "env_file" in service, "secrets must come from an env_file, not be inlined"

    text = _COMPOSE_PATH.read_text(encoding="utf-8")
    code_lines = [line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    leaked = [line for line in code_lines if _SECRET_LOOKING_KEYS.search(line)]
    assert leaked == [], f"a secret-shaped name appears outside a comment: {leaked}"


@pytest.mark.os_agnostic
def test_the_state_directory_setting_matches_the_state_volume_mount() -> None:
    service = _service()
    directory = service["environment"]["SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY"]

    volumes = service["volumes"]
    state_mounts = [v for v in volumes if v.startswith("soundtouch-watchdog-state:")]
    assert len(state_mounts) == 1
    _volume, target = state_mounts[0].split(":", 1)

    assert target == directory


@pytest.mark.os_agnostic
def test_the_named_volumes_are_external_under_the_names_the_chown_step_creates() -> None:
    """Without ``name:``, Compose prefixes the project name, so the volumes the documented chown
    step prepared would not be the ones mounted; ``external`` makes `up` refuse until they exist."""
    volumes = _load_yaml(_COMPOSE_PATH)["volumes"]

    assert volumes == {key: {"name": key, "external": True} for key in volumes}
    assert set(volumes) == {"soundtouch-watchdog-state", "soundtouch-watchdog-uv-cache"}


@pytest.mark.os_agnostic
def test_the_env_example_documents_every_secret_named_in_the_compose_comments() -> None:
    env_example = _ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    for name in (
        "SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_PASSWORD",
        "SOUNDTOUCH_WATCHDOG___WATCHDOG__NTFY__TOKEN",
        "SOUNDTOUCH_WATCHDOG___WATCHDOG__HEARTBEAT__SECRET_URL",
        "SOUNDTOUCH_WATCHDOG___WATCHDOG__ADMIN__PASSWORD",
    ):
        assert f"{name}=" in env_example


@pytest.fixture(scope="session")
def git_check_ignore() -> list[str]:
    """``git check-ignore -q`` from this checkout, or a skip where git or the repository is missing."""
    git = shutil.which("git")
    if git is None or not (_ROOT / ".git").exists():
        pytest.skip("not a git checkout with git installed")
    return [git, "-C", str(_ROOT), "check-ignore", "-q"]


@pytest.mark.os_agnostic
def test_a_filled_in_env_file_beside_the_example_is_ignored_by_git(git_check_ignore: list[str]) -> None:
    filled_in = _ENV_EXAMPLE_PATH.with_name("soundtouch-watchdog.env")

    ignored = run_command([*git_check_ignore, str(filled_in)], timeout_s=120)
    example = run_command([*git_check_ignore, str(_ENV_EXAMPLE_PATH)], timeout_s=120)

    assert ignored.returncode == 0, "the filled-in secrets file would be committable"
    assert example.returncode == 1, "control: the template itself must stay tracked"


def _version(text: str) -> tuple[int, int, int] | None:
    """``X.Y.Z`` (or ``vX.Y.Z``) at the start of ``text`` as numbers; ``None`` when it names none."""
    match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    return None if match is None else (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _compose_too_old(found: str, *, minimum: str) -> str | None:
    """Why the Compose that answered ``found`` (``docker compose version --short``) cannot run
    compose.yaml (its ``configs:`` content needs ``minimum``); ``None`` when it can."""
    version, needed = _version(found), _version(minimum)
    assert needed is not None, minimum
    if version is None:
        return f"'docker compose version --short' named no version ({found.strip()!r})"
    if version < needed:
        return f"Compose {found.strip()} is older than the v{minimum} compose.yaml needs for its configs: content"
    return None


@pytest.fixture(scope="session")
def docker_compose() -> list[str]:
    """The full-path argv of a `docker compose` (plugin) at or above the minimum compose.yaml pins,
    resolved on first use rather than at import, so collecting this module runs no subprocess; a
    skip, naming why, where there is none, only a standalone `docker-compose` (v1 or v2, neither
    is the plugin), or an older plugin."""
    (minimum,) = set(_COMPOSE_MINIMUM.findall(_COMPOSE_PATH.read_text(encoding="utf-8")))
    docker = shutil.which("docker")
    answered = None if docker is None else run_command([docker, "compose", "version", "--short"], timeout_s=120)
    if docker is None or answered is None or answered.returncode != 0:
        # A standalone Compose v2 also installs its binary as `docker-compose`, so its mere
        # presence does not say "legacy v1" - only that the `docker compose` plugin is missing.
        found = (
            "a standalone docker-compose (not the docker compose plugin)"
            if shutil.which("docker-compose")
            else "no docker"
        )
        pytest.skip(f"{found}: compose.yaml needs Docker Compose v{minimum} or newer")
    too_old = _compose_too_old(answered.stdout, minimum=minimum)
    if too_old is not None:
        pytest.skip(too_old)
    return [docker, "compose"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("found", "usable"),
    [("2.23.1\n", True), ("v2.29.7", True), ("5.1.4", True), ("2.23.0", False), ("1.29.2", False), ("", False)],
)
def test_a_compose_older_than_the_pinned_minimum_is_skipped_not_run(found: str, usable: bool) -> None:
    assert (_compose_too_old(found, minimum="2.23.1") is None) == usable


@pytest.fixture
def deployment(tmp_path: Path) -> Path:
    """INSTALL.md's Route B steps, in a scratch deployment directory outside the checkout.

    The template stands in for the filled-in env file, as copying it is the documented first step.
    """
    target = tmp_path / "deploy"
    (target / "config").mkdir(parents=True)
    (target / "wheels").mkdir()
    shutil.copyfile(_COMPOSE_PATH, target / "compose.yaml")
    shutil.copyfile(_PRERELEASE_PATH, target / "compose.prerelease.yaml")
    shutil.copyfile(_ENV_EXAMPLE_PATH, target / "soundtouch-watchdog.env")
    return target


def _resolved(docker_compose: list[str], deployment: Path, *files: str) -> dict[str, Any]:
    chosen = [word for name in files for word in ("-f", name)]
    result = run_command([*docker_compose, *chosen, "config", "--format", "json"], cwd=str(deployment), timeout_s=120)
    assert result.returncode == 0, result.stderr
    services = cast("dict[str, Any]", json.loads(result.stdout)["services"])
    return cast("dict[str, Any]", services["soundtouch-watchdog"])


def _bind_sources(service: dict[str, Any]) -> dict[str, str]:
    volumes = cast("list[dict[str, Any]]", service["volumes"])
    return {volume["target"]: volume["source"] for volume in volumes if volume["type"] == "bind"}


@pytest.mark.os_agnostic
def test_compose_in_the_deployment_directory_mounts_its_own_config_and_reads_its_env_file(
    docker_compose: list[str], deployment: Path
) -> None:
    """`config -q` alone also checks that the env_file it names exists; the resolved form shows
    where each relative path landed, which is what the review found pointing into the checkout."""
    quiet = run_command([*docker_compose, "config", "-q"], cwd=str(deployment), timeout_s=120)
    assert quiet.returncode == 0, quiet.stderr

    service = _resolved(docker_compose, deployment, "compose.yaml")

    assert _bind_sources(service) == {"/etc/xdg/soundtouch-watchdog": str(deployment / "config")}
    assert service["environment"]["SOUNDTOUCH_WATCHDOG___EMAIL__SMTP_PASSWORD"] == ""


@pytest.mark.os_agnostic
def test_the_prerelease_override_adds_the_wheels_mount_and_keeps_the_rest(
    docker_compose: list[str], deployment: Path
) -> None:
    service = _resolved(docker_compose, deployment, "compose.yaml", "compose.prerelease.yaml")

    assert _bind_sources(service) == {
        "/etc/xdg/soundtouch-watchdog": str(deployment / "config"),
        "/wheels": str(deployment / "wheels"),
    }
    assert service["command"][:3] == ["uvx", "--from", f"/wheels/{_WHEEL_NAME}"]
    assert service["environment"]["UV_CACHE_DIR"] == "/var/cache/uv"


#: Paths excluded from test_no_tracked_file_mentions_the_removed_uv_exclude_newer_mechanism:
#: handover.md only, the controller's dated session record, replaced wholesale every session and
#: describing a past state (including a mechanism since removed) by design, so a stale mention in
#: it is not a regression (an owner's decision for that one file); and .bmk-cooldown.mk, which bmk
#: generates and regenerates on every release beside the Makefile that includes it: its uv flags
#: set the cooldown of bmk's own tool env, not how this project's compose example resolves, so a
#: per-package flag there is no mention of the removed mechanism. This test's own source needs no
#: exclusion: the two patterns below are assembled from fragments, so this file's definitions and
#: docstrings cannot match its own scan.
_STALE_SCAN_EXCLUDED = {"handover.md", ".bmk-cooldown.mk"}

#: The bare environment variable the `exclude-newer` key in compose.yaml's `uv_resolution`
#: config stands in for, which must not come back. The
#: "UV_EXCLUDE_NEWER_PACKAGE" spelling never existed as a working mechanism
#: (test_the_package_pin_is_exempt_from_the_dependency_resolution_instant documents that uv does
#: not read it), so it is excluded from this scan by the negative lookahead. Spelled from
#: fragments so this definition's own source text does not match the scan below.
_OLD_BARE_EXCLUDE_NEWER_ENV_VAR = re.compile("UV_EXCLUDE" + "_NEWER" + r"(?!_PACKAGE)")
#: The per-call CLI flag spelling the `exclude-newer-package` config-file table stands in for,
#: which must not come back either; spelled from fragments for the same reason.
_STALE_EXCLUDE_NEWER_PACKAGE_FLAG = re.compile("--exclude" + "-newer-package")

#: Where INSTALL.md stops describing a plain ``uv tool install``, whose cooldown needs the
#: per-package flag, and starts describing the service and container setups, where it is stale.
_SERVICE_HEADING = "\n## Running as a service\n"


def _text_where_the_package_flag_is_stale(relative: str, text: str) -> str:
    """The part of a tracked file in which the per-package flag is the removed mechanism.

    README.md and docs/usage.md show only the plain install and ``uvx`` lines, and INSTALL.md opens
    with them; every other file is scanned whole.
    """
    if relative in {"README.md", "docs/usage.md"}:
        return ""
    if relative == "INSTALL.md":
        assert text.count(_SERVICE_HEADING) == 1, "INSTALL.md lost the heading this scan starts at"
        return text.partition(_SERVICE_HEADING)[2]
    return text


@pytest.mark.os_agnostic
def test_no_tracked_file_mentions_the_removed_uv_exclude_newer_mechanism() -> None:
    """Closes a shape found three times over: a tracked file that
    still talks about the old bare exclude-newer environment variable or its old per-call CLI
    flag spelling (the two patterns above give the exact old spellings), both replaced this round
    by keys in compose.yaml's ``uv_resolution`` config, is the same stale-mechanism regression
    wherever it recurs."""
    git = shutil.which("git")
    if git is None or not (_ROOT / ".git").exists():
        pytest.skip("not a git checkout with git installed")
    listing = run_command([git, "-C", str(_ROOT), "ls-files", "-z"], timeout_s=120)
    assert listing.returncode == 0, listing.stderr
    tracked = [name for name in listing.stdout.split("\0") if name]
    assert tracked, "git ls-files returned nothing; this guard would pass vacuously"

    offenders: list[str] = []
    for relative in tracked:
        if relative in _STALE_SCAN_EXCLUDED:
            continue
        path = _ROOT / relative
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError, OSError:
            continue
        flag_text = _text_where_the_package_flag_is_stale(relative, text)
        if _OLD_BARE_EXCLUDE_NEWER_ENV_VAR.search(text) or _STALE_EXCLUDE_NEWER_PACKAGE_FLAG.search(flag_text):
            offenders.append(relative)

    assert offenders == []
