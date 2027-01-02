"""The published docs name the project the way pyproject.toml publishes it.

The GitHub repository slug comes from ``[project.urls] Repository`` and the PyPI distribution
name from ``[project] name``. A link spelled differently from the slug points at a repository
that does not exist, except a github.com link differing only in letter case, which GitHub
resolves; an install command spelled differently from the name still resolves on PyPI (PEP 503
normalises ``_`` to ``-``) but disagrees with every other place the name appears.

A reference counts as naming THIS project when its PEP 503 normalised form equals the project
name's. That keeps links to sibling repositories under the same owner (``bitranox/<other>``)
and install lines for other tools (``pip install uv``) out of the check.

The licence is stated the same way everywhere: ``LICENSE``, the ``license`` field and licence
classifier of ``pyproject.toml``, the plugin manifest, and every line of the tracked Markdown
and notebooks that states a licence, all say MIT. A line states a licence when it names one (MIT,
AGPL or Affero, GPL, Apache, BSD) and also says "licence" or "license"; a publication such as
MIT Technology Review is not a licence.

The repo is its own Claude Code marketplace: ``.claude-plugin/marketplace.json`` lists one
plugin, this repo (``source`` "."), and ``.claude-plugin/plugin.json`` carries the package's
version, since an install re-fetches the skill only when that version changes. The skill under
``skills/<plugin name>/SKILL.md`` is named after the plugin and tells a reader how to install it.
"""

from __future__ import annotations

import re
import shutil
import tomllib
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import NamedTuple, Protocol, TextIO, cast

import pytest
from pydantic import BaseModel, ConfigDict
from ruamel.yaml import YAML

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.systemd import run_command

_ROOT = Path(__file__).parent.parent
_DOCS = ("README.md", "INSTALL.md", "docs/usage.md", "docs/library.md", "SECURITY.md", "notebooks/Quickstart.ipynb")


class Comparison(Enum):
    """How the host a reference points at compares the name in it with the published one."""

    EXACT = "exact"
    IGNORE_CASE = "ignore case"


@dataclass(frozen=True, slots=True)
class RepoHost:
    """A URL shape that names a repository by owner and slug, and how its host compares the slug."""

    url: re.Pattern[str]
    comparison: Comparison


# Owners are compared ignoring case wherever they appear: GitHub accounts and DNS names both are.
# github.com answers 200 for a repository name in any case; a GitHub Pages project path in another
# case answers 404. The other hosts were not measured, so a case-only difference there is
# reported rather than passed.
_OWNER_SLUG = r"/(?P<owner>[A-Za-z0-9_-]+)/(?:projects/)?(?P<ref>[A-Za-z0-9_-]+)"
_REPO_HOSTS = (
    RepoHost(re.compile(r"github\.com" + _OWNER_SLUG), Comparison.IGNORE_CASE),
    RepoHost(
        re.compile(
            r"(?:raw\.githubusercontent\.com|codespaces\.new|codecov\.io/(?:gh|github)|qlty\.sh/gh"
            r"|colab\.research\.google\.com/github)" + _OWNER_SLUG
        ),
        Comparison.EXACT,
    ),
    RepoHost(re.compile(r"(?P<owner>[A-Za-z0-9-]+)\.github\.io/(?P<ref>[A-Za-z0-9_-]+)"), Comparison.EXACT),
)
# Hosts whose path names a PyPI distribution.
_PYPI_HOST_URL = re.compile(
    r"(?:pypi\.org/project|img\.shields\.io/pypi/[a-z]+|pepy\.tech/(?:projects?|badge|personalized-badge)"
    r"|badge\.fury\.io/py)/(?P<ref>[A-Za-z0-9_-]+)"
)
# The leftmost match wins, so ``uv pip install`` is read as one verb, not as ``pip install``.
# The run verbs name their source with an option, after which the next word is a program name:
# ``from_run`` takes ``--from``, ``spec_run`` takes ``--spec`` (pipx 1.19.2, ``pipx run --help``).
_INSTALL_VERB = re.compile(
    r"\b(?:(?P<from_run>uvx|uv\s+tool\s+run)|(?P<spec_run>pipx\s+run)|uv\s+pip\s+install"
    r"|uv\s+tool\s+(?:install|upgrade)|uv\s+add|pip(?:3(?:\.\d+)?)?\s+install|pipx\s+(?:install|upgrade)"
    r"|poetry\s+add|pdm\s+add)\s"
)
# A shell line ending in a backslash continues on the next one.
_CONTINUATION = "\\"
# A shell line can hold several commands; only the install command's own words name a distribution.
_COMMAND_SEPARATOR = re.compile(r"&&|\|\|?|;")
_TOKEN = re.compile(r"""[^\s"'`]+""")
_REQUIREMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ARTIFACT_SUFFIXES = (".whl", ".tar.gz")

_PROJECT_LICENCE = "MIT"
_LICENCE_WORD = re.compile(r"licen", re.IGNORECASE)
# The dated plans are records of the work: they quote a defect as a finding ("the page claims
# the GNU AGPL v3"), so a licence they name is a finding reported, not this project's licence.
_RECORD_DIRS = ("docs/plans/",)


@dataclass(frozen=True, slots=True)
class LicenceName:
    """A licence, and the spellings that name it in prose."""

    name: str
    pattern: re.Pattern[str]


_LICENCE_NAMES = (
    LicenceName("MIT", re.compile(r"\bMIT\b(?!\s+Technology\s+Review)")),
    LicenceName("AGPL", re.compile(r"\bAGPL|\bAffero\b")),
    LicenceName("GPL", re.compile(r"\bL?GPL|\b[Gg]eneral [Pp]ublic [Ll]icen[cs]e\b")),
    LicenceName("Apache", re.compile(r"\bApache\b")),
    LicenceName("BSD", re.compile(r"\bBSD\b")),
)


@dataclass(frozen=True, slots=True)
class LicenceStatement:
    """One line of the docs that states a licence, and the licences it names."""

    where: str
    names: frozenset[str]


class _LicenceTable(BaseModel):
    text: str


class _ProjectLicence(BaseModel):
    """The ``[project]`` keys that declare the licence; ``license`` is a table or an SPDX string."""

    license: str | _LicenceTable
    classifiers: list[str]


class _PluginManifest(BaseModel):
    """The ``plugin.json`` keys these tests compare; Claude Code reads more, which pass through."""

    name: str
    version: str
    license: str
    homepage: str
    repository: str


class _MarketplacePlugin(BaseModel):
    name: str
    source: str


class _Marketplace(BaseModel):
    name: str
    plugins: list[_MarketplacePlugin]


class _SkillFrontMatter(BaseModel):
    """A SKILL.md front matter: Claude Code needs both keys, and this skill sets no other."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str


class _SafeYamlLoader(Protocol):
    """ruamel.yaml's ``YAML.load`` is typed ``(stream: Unknown) -> Any``: this typed facade is cast
    onto the real loader once, so the member access is fully typed rather than suppressed."""

    def load(self, stream: TextIO | str) -> object: ...


_PLUGIN_DIR = _ROOT / ".claude-plugin"
# The limit Claude Code puts on a skill's description; a longer one is cut in the skill listing.
_DESCRIPTION_MAX = 1024


@dataclass(frozen=True, slots=True)
class PublishedNames:
    """The two spellings pyproject.toml publishes."""

    owner: str
    repo_slug: str
    distribution: str


@dataclass(frozen=True, slots=True)
class NameRef:
    """A name a doc line uses for the project, the published spelling, and how to compare the two."""

    spelled: str
    expected: str
    comparison: Comparison

    def is_correct(self) -> bool:
        """Whether ``spelled`` is the published spelling, as the referenced host compares names."""
        if self.comparison is Comparison.IGNORE_CASE:
            return self.spelled.casefold() == self.expected.casefold()
        return self.spelled == self.expected


@dataclass(frozen=True, slots=True)
class Mention:
    """One place a doc names the project, and the name it uses there."""

    where: str
    ref: NameRef


class _Cell(BaseModel):
    """A notebook cell; nbformat stores its source as one string or as a list of lines."""

    source: str | list[str]


class _Notebook(BaseModel):
    cells: list[_Cell]


def _normalise(name: str) -> str:
    """PEP 503 name normalisation, so ``soundtouch_watchdog`` and ``soundtouch-watchdog`` compare equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _published_names() -> PublishedNames:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    repository = str(project["urls"]["Repository"])
    match = re.fullmatch(r"https://github\.com/(?P<owner>[^/]+)/(?P<slug>[^/]+?)(?:\.git)?", repository)
    assert match, f"Repository URL is not a github.com repository URL: {repository}"
    return PublishedNames(owner=match["owner"], repo_slug=match["slug"], distribution=str(project["name"]))


def _doc_lines(relative: str) -> list[tuple[str, str]]:
    """(location, text) of each line a reader sees: a notebook's cell sources, any other file's text.

    A notebook stores each cell's source as one JSON string, so its file line numbers would not
    point at the line; its locations name the cell and the line inside it instead.
    """
    path = _ROOT / relative
    if path.suffix != ".ipynb":
        return [
            (f"{relative}:{number}", line)
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        ]
    notebook = _Notebook.model_validate_json(path.read_text(encoding="utf-8"))
    lines: list[tuple[str, str]] = []
    for cell_number, cell in enumerate(notebook.cells, start=1):
        text = cell.source if isinstance(cell.source, str) else "".join(cell.source)
        lines.extend(
            (f"{relative} cell {cell_number} line {number}", line)
            for number, line in enumerate(text.splitlines(), start=1)
        )
    return lines


def _url_mentions(line: str, names: PublishedNames) -> list[NameRef]:
    """Every host URL on ``line`` that names this project."""
    repo_refs = [
        NameRef(match["ref"], names.repo_slug, host.comparison)
        for host in _REPO_HOSTS
        for match in host.url.finditer(line)
        if match["owner"].casefold() == names.owner.casefold()
        and _normalise(match["ref"]) == _normalise(names.repo_slug)
    ]
    pypi_refs = [
        NameRef(match["ref"], names.distribution, Comparison.EXACT)
        for match in _PYPI_HOST_URL.finditer(line)
        if _normalise(match["ref"]) == _normalise(names.distribution)
    ]
    return repo_refs + pypi_refs


def _install_arguments(line: str) -> list[str]:
    """The distribution names an install command on ``line`` passes, options and paths left out.

    A wheel or sdist path is a file name, not a distribution name, and a ``git+`` URL is a
    repository link that ``_url_mentions`` already checks, so neither is returned. Each command of
    the line (split at ``&&``, ``||``, ``;`` and ``|``) is read on its own, so a program run after
    the install is not taken for a distribution.
    """
    return [name for command in _COMMAND_SEPARATOR.split(line) for name in _command_arguments(command)]


def _command_arguments(command: str) -> list[str]:
    """The distribution names one shell command passes to its install verb; empty without one."""
    verb = _INSTALL_VERB.search(command)
    if verb is None:
        return []
    tokens = _TOKEN.findall(command[verb.end() :].split(" #", 1)[0])
    option = _source_option(verb)
    source = _option_value(tokens, option) if option is not None else None
    if source is not None:
        # ``uvx --from <source> <program> ...`` installs only <source>; the rest is the command it runs.
        tokens = [source]
    return [name for name in map(_distribution_name, tokens) if name]


def _source_option(verb: re.Match[str]) -> str | None:
    """The option a run verb names its source with; ``None`` for a verb that only installs."""
    if verb["from_run"]:
        return "--from"
    if verb["spec_run"]:
        return "--spec"
    return None


def _option_value(tokens: list[str], option: str) -> str | None:
    """The value of ``option`` (``--opt X`` or ``--opt=X``) among ``tokens``; ``None`` without one."""
    for index, token in enumerate(tokens):
        if token.startswith(f"{option}="):
            return token.removeprefix(f"{option}=")
        if token == option and index + 1 < len(tokens):
            return tokens[index + 1]
    return None


def _distribution_name(token: str) -> str:
    """The distribution ``token`` names; empty for an option, a path, an artifact or a ``git+`` URL."""
    if token.startswith(("-", ".", "git+")) or "/" in token or token.endswith(_ARTIFACT_SUFFIXES):
        return ""
    requirement = _REQUIREMENT_NAME.match(token)
    return requirement.group(0) if requirement else ""


def _mentions(line: str, names: PublishedNames) -> list[NameRef]:
    install_refs = [
        NameRef(argument, names.distribution, Comparison.EXACT)
        for argument in _install_arguments(line)
        if _normalise(argument) == _normalise(names.distribution)
    ]
    return _url_mentions(line, names) + install_refs


def _line_mentions(lines: list[tuple[str, str]], names: PublishedNames) -> list[Mention]:
    """Every mention of this project in ``lines``, (location, text) pairs as ``_doc_lines`` gives them."""
    return [
        Mention(where=where, ref=ref) for where, line in _joined_continuations(lines) for ref in _mentions(line, names)
    ]


def _joined_continuations(lines: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """``lines`` with each line ending in a backslash joined to the next, at the first line's location.

    ``pip install \\`` followed by the name on the next line is one command; read line by line, the
    verb and the name would never meet.
    """
    joined: list[tuple[str, str]] = []
    pending: tuple[str, str] | None = None
    for where, text in lines:
        start, line = (pending[0], f"{pending[1]} {text}") if pending is not None else (where, text)
        if line.endswith(_CONTINUATION):
            pending = (start, line.removesuffix(_CONTINUATION))
        else:
            pending = None
            joined.append((start, line))
    if pending is not None:
        joined.append(pending)
    return joined


def _all_mentions(names: PublishedNames) -> list[Mention]:
    return [mention for relative in _DOCS for mention in _line_mentions(_doc_lines(relative), names)]


@pytest.mark.os_agnostic
def test_docs_name_the_project_as_pyproject_publishes_it() -> None:
    mentions = _all_mentions(_published_names())
    # An empty scan passes every assertion below, so a pattern that stopped matching anything
    # would read as a clean doc set: require the scan to have found the badges and install lines.
    assert len(mentions) >= 10, f"the scan found only {len(mentions)} mention(s); a pattern no longer matches"
    wrong = [f"{m.where}: {m.ref.spelled!r} (expected {m.ref.expected!r})" for m in mentions if not m.ref.is_correct()]
    assert wrong == [], "docs spell the project differently from pyproject.toml:\n" + "\n".join(wrong)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "line",
    [
        "pip install dist/soundtouch_watchdog-*.whl",
        "pip install soundtouch_watchdog-0.1.4-py3-none-any.whl",
        "pip install dist/soundtouch_watchdog-*.tar.gz   # sdist",
        '  "$(command -v uv)" tool install ./dist/soundtouch_watchdog-0.1.4-py3-none-any.whl',
        "python -m soundtouch_watchdog info",
        "python -m pip install pipx",
    ],
)
def test_install_lines_without_a_distribution_name_are_not_read_as_one(line: str) -> None:
    names = PublishedNames(owner="bitranox", repo_slug="soundtouch-watchdog", distribution="soundtouch-watchdog")
    assert _mentions(line, names) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("line", "spelled"),
    [
        ("uvx soundtouch_watchdog@latest --help", "soundtouch_watchdog"),
        ("pipx upgrade soundtouch_watchdog", "soundtouch_watchdog"),
        ("poetry add soundtouch_watchdog     # as dependency", "soundtouch_watchdog"),
        ("uv tool run --from soundtouch_watchdog soundtouch-watchdog info", "soundtouch_watchdog"),
        ("# !{sys.executable} -m pip install --upgrade soundtouch_watchdog", "soundtouch_watchdog"),
        ('pip install "git+https://github.com/bitranox/soundtouch_watchdog@v1.0.0"', "soundtouch_watchdog"),
        ("[![PyPI](https://img.shields.io/pypi/v/soundtouch_watchdog.svg)]", "soundtouch_watchdog"),
        # GitHub resolves an owner in any case, so the owner's case does not hide the slug.
        ("https://github.com/Bitranox/soundtouch_watchdog", "soundtouch_watchdog"),
        ("https://raw.githubusercontent.com/bitranox/soundtouch_watchdog/main/x.png", "soundtouch_watchdog"),
        ("https://codecov.io/github/bitranox/soundtouch_watchdog", "soundtouch_watchdog"),
        (
            "https://colab.research.google.com/github/bitranox/soundtouch_watchdog/blob/main/a.ipynb",
            "soundtouch_watchdog",
        ),
        ("https://bitranox.github.io/soundtouch_watchdog/", "soundtouch_watchdog"),
        ("https://pepy.tech/project/soundtouch_watchdog", "soundtouch_watchdog"),
        ("https://static.pepy.tech/badge/soundtouch_watchdog/month", "soundtouch_watchdog"),
        ("https://badge.fury.io/py/soundtouch_watchdog.svg", "soundtouch_watchdog"),
        ("pip3 install soundtouch_watchdog", "soundtouch_watchdog"),
        ("pip3.12 install soundtouch_watchdog", "soundtouch_watchdog"),
        ("pipx run soundtouch_watchdog info", "soundtouch_watchdog"),
        ("pipx run --spec soundtouch_watchdog soundtouch-watchdog info", "soundtouch_watchdog"),
    ],
)
def test_a_misspelled_mention_is_read_with_its_spelling(line: str, spelled: str) -> None:
    names = PublishedNames(owner="bitranox", repo_slug="soundtouch-watchdog", distribution="soundtouch-watchdog")
    assert [ref.spelled for ref in _mentions(line, names)] == [spelled]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("line", "spelled"),
    [
        # Both console scripts exist, so a command run after the install names a program, not a
        # distribution: only the install command's own arguments are read.
        ("uvx soundtouch-watchdog info && soundtouch_watchdog --version", ["soundtouch-watchdog"]),
        ("uvx soundtouch-watchdog info || soundtouch_watchdog --version", ["soundtouch-watchdog"]),
        ("pipx install soundtouch-watchdog; soundtouch_watchdog --version", ["soundtouch-watchdog"]),
        ("uvx soundtouch-watchdog info | soundtouch_watchdog --version", ["soundtouch-watchdog"]),
        # With --from, the command after the source is a program name too.
        ("uvx --from soundtouch-watchdog soundtouch_watchdog --version", ["soundtouch-watchdog"]),
        ("uv tool run --from=soundtouch-watchdog soundtouch_watchdog info", ["soundtouch-watchdog"]),
        # pipx run names its source with --spec (pipx 1.19.2, ``pipx run --help``).
        ("pipx run --spec soundtouch-watchdog soundtouch_watchdog --version", ["soundtouch-watchdog"]),
        ("pipx run --spec=soundtouch-watchdog soundtouch_watchdog --version", ["soundtouch-watchdog"]),
        # A second install command after a separator is still read.
        (
            "uvx soundtouch-watchdog info && pipx install soundtouch_watchdog",
            ["soundtouch-watchdog", "soundtouch_watchdog"],
        ),
    ],
)
def test_only_the_install_command_s_own_arguments_are_read(line: str, spelled: list[str]) -> None:
    names = PublishedNames(owner="bitranox", repo_slug="soundtouch-watchdog", distribution="soundtouch-watchdog")
    assert [ref.spelled for ref in _mentions(line, names)] == spelled


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("line", "correct"),
    [
        # github.com answers 200 for a repository name in any case; GitHub Pages answers 404 for a
        # project path in another case, and PyPI names are held to the published spelling.
        ("https://github.com/bitranox/Soundtouch-Watchdog", True),
        ("https://github.com/Bitranox/soundtouch-watchdog", True),
        ("https://github.com/bitranox/Soundtouch_Watchdog", False),
        ("https://bitranox.github.io/Soundtouch-Watchdog/", False),
        ("pip install Soundtouch-Watchdog", False),
    ],
)
def test_a_mention_is_correct_as_its_host_compares_names(line: str, correct: bool) -> None:
    names = PublishedNames(owner="bitranox", repo_slug="soundtouch-watchdog", distribution="soundtouch-watchdog")
    assert [ref.is_correct() for ref in _mentions(line, names)] == [correct]


@pytest.mark.os_agnostic
def test_an_install_command_continued_on_the_next_line_is_read() -> None:
    names = PublishedNames(owner="bitranox", repo_slug="soundtouch-watchdog", distribution="soundtouch-watchdog")
    lines = [
        ("INSTALL.md:7", "pip install --user \\"),
        ("INSTALL.md:8", "    soundtouch_watchdog"),
        ("INSTALL.md:9", ""),
    ]
    found = [(mention.where, mention.ref.spelled) for mention in _line_mentions(lines, names)]
    assert found == [("INSTALL.md:7", "soundtouch_watchdog")]


def _licences_named(line: str) -> frozenset[str]:
    """The licences ``line`` states; empty when it states none.

    A line states a licence when it names one and also says "licence" or "license", so an
    acronym in passing ("under the AGPL, anyone who ...") or a publication's name is no statement.
    """
    if not _LICENCE_WORD.search(line):
        return frozenset()
    return frozenset(licence.name for licence in _LICENCE_NAMES if licence.pattern.search(line))


def _tracked_docs() -> list[str]:
    """Every tracked Markdown file and notebook except the dated plans."""
    git = shutil.which("git")
    if git is None or not (_ROOT / ".git").exists():
        pytest.skip("not a git checkout with git installed")
    # A GIT_DIR or GIT_WORK_TREE exported by a hook or a caller in another repo outranks ``-C``.
    listing = run_command(
        [git, "-C", str(_ROOT), "ls-files", "-z", "--", "*.md", "*.ipynb"], drop_env_prefixes=("GIT_",), timeout_s=120
    )
    assert listing.returncode == 0, listing.stderr
    return [name for name in listing.stdout.split("\0") if name and not name.startswith(_RECORD_DIRS)]


@pytest.mark.os_agnostic
def test_tracked_docs_lists_this_checkout_whatever_git_dir_the_caller_exported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    foreign = tmp_path / "foreign"
    created = run_command([git, "init", "-q", str(foreign)], drop_env_prefixes=("GIT_",), timeout_s=60)
    assert created.returncode == 0, created.stderr
    # A git hook exports GIT_DIR (a linked worktree's push does); git obeys it over ``-C``.
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    assert "README.md" in _tracked_docs()


def _licence_statements(relatives: list[str]) -> list[LicenceStatement]:
    return [
        LicenceStatement(where=where, names=names)
        for relative in relatives
        for where, line in _doc_lines(relative)
        if (names := _licences_named(line))
    ]


@pytest.mark.os_agnostic
def test_every_licence_statement_in_the_tracked_docs_says_mit() -> None:
    statements = _licence_statements(_tracked_docs())
    # The README badge and ai-transparency.md's licence section each state the licence; a scan
    # that finds fewer stopped reading the docs, and an empty scan passes the assertion below.
    assert len(statements) >= 2, f"the scan found only {len(statements)} licence statement(s)"
    wrong = [f"{s.where}: names {sorted(s.names)}" for s in statements if _PROJECT_LICENCE not in s.names]
    assert wrong == [], f"docs state a licence other than {_PROJECT_LICENCE}:\n" + "\n".join(wrong)


@pytest.mark.os_agnostic
def test_license_file_pyproject_and_plugin_manifest_declare_mit() -> None:
    license_text = (_ROOT / "LICENSE").read_text(encoding="utf-8")
    title = next(line.strip() for line in license_text.splitlines() if line.strip())
    assert title == f"{_PROJECT_LICENCE} License"

    project = _ProjectLicence.model_validate(
        tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    )
    declared = project.license if isinstance(project.license, str) else project.license.text
    assert declared == _PROJECT_LICENCE
    licence_classifiers = [c for c in project.classifiers if c.startswith("License ::")]
    assert licence_classifiers == [f"License :: OSI Approved :: {_PROJECT_LICENCE} License"]

    assert _plugin_manifest().license == _PROJECT_LICENCE


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)", {"MIT"}),
        ("The text and code here are under the GNU Affero General Public License v3.0 (see", {"AGPL", "GPL"}),
        ("Released under the Apache License 2.0.", {"Apache"}),
        ("a BSD-3-Clause licence", {"BSD"}),
        ("licensed under GPLv3", {"GPL"}),
        ("MIT Technology Review on licence terms", set[str]()),
        ("Under the AGPL, anyone who passes it on", set[str]()),
        ("pip-audit reads the licences of the dependencies", set[str]()),
    ],
)
def test_a_line_states_the_licences_it_names_beside_the_word_licence(line: str, named: set[str]) -> None:
    assert _licences_named(line) == named


@pytest.mark.os_agnostic
def test_ai_stance_citing_mit_technology_review_is_not_a_licence_statement() -> None:
    cited = [line for _where, line in _doc_lines("ai-stance.md") if "MIT Technology Review" in line]
    assert cited, "ai-stance.md no longer cites MIT Technology Review; this pinned case checks nothing"
    assert [_licences_named(line) for line in cited] == [frozenset()] * len(cited)


def _read_text(path: Path) -> str:
    """``path``'s text; a missing file fails as an assertion that names it, not an OSError."""
    assert path.is_file(), f"{path.relative_to(_ROOT)} is missing"
    return path.read_text(encoding="utf-8")


def _plugin_manifest() -> _PluginManifest:
    return _PluginManifest.model_validate_json(_read_text(_PLUGIN_DIR / "plugin.json"))


class _SkillText(NamedTuple):
    front: _SkillFrontMatter
    body: str


def _skill_text(name: str) -> _SkillText:
    """The front matter and the body of ``skills/<name>/SKILL.md``."""
    text = _read_text(_ROOT / "skills" / name / "SKILL.md")
    match = re.fullmatch(r"---\n(?P<front>.*?)\n---\n(?P<body>.*)", text, flags=re.DOTALL)
    assert match, f"skills/{name}/SKILL.md does not start with a --- front matter block"
    yaml = cast("_SafeYamlLoader", YAML(typ="safe"))
    return _SkillText(_SkillFrontMatter.model_validate(yaml.load(match["front"])), match["body"])


@pytest.mark.os_agnostic
def test_skill_gives_the_state_back_and_links_the_manuals_where_an_installed_plugin_finds_them() -> None:
    """The skill has no INSTALL.md beside it, and a reader with root-owned state needs the exact commands."""
    names = _published_names()
    body = _skill_text(_plugin_manifest().name).body
    blob = f"https://github.com/{names.owner}/{names.repo_slug}/blob/main"

    assert [doc for doc in ("INSTALL.md", "CONFIG.md") if f"({blob}/{doc})" not in body] == []
    assert (
        "sudo systemctl stop soundtouch-watchdog.service\n"
        "sudo chown -R soundtouch-watchdog:soundtouch-watchdog /var/lib/soundtouch-watchdog\n"
        "sudo systemctl start soundtouch-watchdog.service\n"
    ) in body


@pytest.mark.os_agnostic
def test_skill_page_names_every_reference_page_and_each_links_back() -> None:
    """A page the table does not name is never opened, and one opened alone needs the way back."""
    name = _plugin_manifest().name
    body = _skill_text(name).body
    pages = sorted((_ROOT / "skills" / name / "references").glob("*.md"))

    assert pages
    assert [page.name for page in pages if f"`references/{page.name}` " not in body] == []
    assert sorted(set(re.findall(r"references/([a-z-]+\.md)", body))) == [page.name for page in pages]
    assert [page.name for page in pages if "(../SKILL.md)" not in _read_text(page)] == []


@pytest.mark.os_agnostic
def test_plugin_manifest_carries_the_package_version() -> None:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    versions = {
        "pyproject.toml": str(project["version"]),
        "__init__conf__.version": __init__conf__.version,
        ".claude-plugin/plugin.json": _plugin_manifest().version,
    }
    assert len(set(versions.values())) == 1, f"the versions differ: {versions}"


@pytest.mark.os_agnostic
def test_readme_codecov_badge_and_its_link_name_the_main_branch() -> None:
    """Without a branch Codecov shows the one it holds as the default, which need not be the repository's."""
    names = _published_names()
    repository = f"{names.owner}/{names.repo_slug}"
    badges = re.findall(r"\[!\[codecov\]\(([^)]+)\)\]\(([^)]+)\)", _read_text(_ROOT / "README.md"))
    assert badges == [
        (
            f"https://codecov.io/gh/{repository}/branch/main/graph/badge.svg",
            f"https://app.codecov.io/gh/{repository}/tree/main",
        )
    ]


@pytest.mark.os_agnostic
def test_marketplace_lists_this_repo_as_its_one_plugin() -> None:
    names = _published_names()
    marketplace = _Marketplace.model_validate_json(_read_text(_PLUGIN_DIR / "marketplace.json"))
    plugin = _plugin_manifest()
    assert marketplace.name == plugin.name == names.distribution
    assert [(p.name, p.source) for p in marketplace.plugins] == [(plugin.name, ".")]


@pytest.mark.os_agnostic
def test_plugin_manifest_points_at_the_published_repository() -> None:
    names = _published_names()
    repository = f"https://github.com/{names.owner}/{names.repo_slug}"
    plugin = _plugin_manifest()
    assert (plugin.homepage, plugin.repository) == (repository, repository)


@pytest.mark.os_agnostic
def test_skill_is_named_after_the_plugin_and_tells_how_to_install_it() -> None:
    names = _published_names()
    plugin = _plugin_manifest()
    front, body = _skill_text(plugin.name)
    assert front.name == plugin.name
    assert front.description.startswith("Use when "), "a skill description says when to use it"
    assert len(front.description) <= _DESCRIPTION_MAX
    assert f"/plugin marketplace add {names.owner}/{names.repo_slug}" in body
    assert f"/plugin install {plugin.name}" in body
