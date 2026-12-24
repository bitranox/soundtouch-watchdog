"""The Quickstart notebook fails on a failing command and installs the checkout it runs in.

CI executes ``notebooks/Quickstart.ipynb`` with nbclient and ``allow_errors=False``, so the
notebook fails only when a cell raises. An IPython ``!`` line never raises whatever its
command returns; ``_exit_code`` holds the return code of the cell's LAST ``!`` line. A
``!`` line is therefore a check only when an ``assert _exit_code == N`` follows it
directly (``N`` a number, or a name the notebook gave one), and the static tests here keep
every one of them that way and every ``soundtouch_watchdog`` command they run one this CLI
has. One more test runs those commands and compares the codes, since CI executes the notebook
at night and not with ``make test``.

The install cell is plain Python handing ``subprocess`` an argument list: IPython
substitutes ``{source}`` into a ``!`` line UNQUOTED, so a checkout under a folder called
``with space`` once reached uv as two arguments. The install tests run that cell's code
as a script, the way a kernel executes it once IPython has nothing of its own to
translate: from a checkout under a folder with a space, with the interpreter it calls
replaced by a stand-in that records the argv it is given and installs nothing. The
stand-in is a ``/bin/sh`` script, which is why those tests need a POSIX host.
"""

from __future__ import annotations

import json
import re
import runpy
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.cli.main import main
from soundtouch_watchdog.composition import build_production

_ROOT = Path(__file__).resolve().parents[1]
_NOTEBOOK = _ROOT / "notebooks" / "Quickstart.ipynb"
_INSTALL_CELL_ID = "github-install"
_EXIT_CODE_ASSERT = re.compile(r"assert _exit_code == ([0-9]+|[A-Z_]+)")
# A code the notebook gives a name before it asserts it.
_NAMED_EXIT_CODE = re.compile(r"([A-Z_]+) = ([0-9]+)")
# A `!` line running this CLI: its options, then the command it names, if any.
_CLI_LINE = re.compile(
    r"!(?:soundtouch_watchdog|\{sys\.executable\} -m soundtouch_watchdog)((?: --[a-z-]+)*)(?: ([a-z][a-z-]*))?"
)

# One line per invocation, each argument ended by a NUL, so a blank inside an
# argument stays visibly inside it.
_RECORDING_STANDIN = "\n".join(
    [
        "#!/bin/sh",
        r"""printf '%s\0' "$@" >> "$ARGV_LOG" """,
        r"""printf '\n' >> "$ARGV_LOG" """,
        "",
    ]
)
_FAILING_STANDIN = "#!/bin/sh\nexit 3\n"


def _code_cells() -> list[tuple[str, list[str]]]:
    """The notebook's code cells, as (cell id, source lines).

    Returns:
        One entry per code cell, in notebook order.
    """
    notebook = json.loads(_NOTEBOOK.read_text(encoding="utf-8"))
    cells: list[tuple[str, list[str]]] = []
    for cell in notebook["cells"]:
        if cell["cell_type"] != "code":
            continue
        source = cell["source"]
        text = source if isinstance(source, str) else "".join(source)
        cells.append((cell.get("id", "?"), text.splitlines()))
    return cells


def _bang_lines() -> list[tuple[str, int, list[str]]]:
    """Every ``!`` line of the notebook with its cell and position.

    Returns:
        (cell id, line index, that cell's lines) for each ``!`` line.
    """
    return [
        (cell_id, index, lines)
        for cell_id, lines in _code_cells()
        for index, line in enumerate(lines)
        if line.lstrip().startswith("!")
    ]


def _install_cell_source() -> str:
    """The code of the notebook's install cell, as a kernel receives it.

    Returns:
        The cell's source joined into one string.

    Raises:
        AssertionError: The notebook has no install cell.
    """
    for cell_id, lines in _code_cells():
        if cell_id == _INSTALL_CELL_ID:
            return "\n".join(lines) + "\n"
    raise AssertionError(f"no cell with id {_INSTALL_CELL_ID!r} in {_NOTEBOOK}")


def _recorded_invocations(log: Path) -> list[list[str]]:
    """Read back the argv of every stand-in run, in the order they ran.

    Args:
        log: The file the stand-in appended to.

    Returns:
        One argument list per invocation, without the program name.
    """
    lines = log.read_bytes().decode("utf-8").split("\n")
    return [line.split("\0")[:-1] for line in lines if line]


def _run_install_cell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, standin_body: str) -> Path:
    """Run the install cell from a checkout under a folder with a space in its name.

    Args:
        tmp_path: The test's own directory.
        monkeypatch: Points the working directory, ``sys.executable`` and the
            stand-in's log for the run.
        standin_body: The shell script the stand-in interpreter runs.

    Returns:
        The checkout the cell ran from.
    """
    checkout = tmp_path / "with space" / "soundtouch-watchdog"
    checkout.mkdir(parents=True)
    shutil.copyfile(_ROOT / "pyproject.toml", checkout / "pyproject.toml")
    standin = tmp_path / "standin-python"
    standin.write_text(standin_body, encoding="utf-8", newline="\n")
    standin.chmod(standin.stat().st_mode | stat.S_IXUSR)
    cell = tmp_path / "install_cell.py"
    cell.write_text(_install_cell_source(), encoding="utf-8", newline="\n")
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(sys, "executable", str(standin))
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.log"))
    runpy.run_path(str(cell), run_name="__main__")
    return checkout


@pytest.mark.os_agnostic
def test_the_notebook_has_shell_lines_to_check() -> None:
    assert len(_bang_lines()) == 8


@pytest.mark.os_agnostic
def test_every_shell_line_is_followed_by_an_exit_code_assert() -> None:
    unchecked = [
        f"{cell_id}: {lines[index]}"
        for cell_id, index, lines in _bang_lines()
        if index + 1 >= len(lines) or not _EXIT_CODE_ASSERT.fullmatch(lines[index + 1].strip())
    ]

    assert unchecked == []


@pytest.mark.os_agnostic
def test_every_shell_line_runs_a_command_the_cli_has() -> None:
    commands = set(cli_mod.cli.commands)
    named = [_CLI_LINE.fullmatch(lines[index].strip()) for _, index, lines in _bang_lines()]
    unknown = [match.group(2) for match in named if match is not None and match.group(2) not in (None, *commands)]

    assert all(match is not None for match in named)
    assert unknown == []


def _expected_exit_codes() -> dict[str, set[int]]:
    """The exit codes the notebook asserts, by the arguments its lines hand the CLI.

    Returns:
        One entry per argument string; a set, as several cells may run one command.
    """
    named = {
        match.group(1): int(match.group(2))
        for _, lines in _code_cells()
        for line in lines
        if (match := _NAMED_EXIT_CODE.fullmatch(line)) is not None
    }
    expected: dict[str, set[int]] = {}
    for _, index, lines in _bang_lines():
        command = _CLI_LINE.fullmatch(lines[index].strip())
        asserted = _EXIT_CODE_ASSERT.fullmatch(lines[index + 1].strip())
        assert command is not None
        assert asserted is not None
        arguments = f"{command.group(1)} {command.group(2) or ''}".strip()
        expected.setdefault(arguments, set()).add(named[code] if (code := asserted.group(1)) in named else int(code))
    return expected


@pytest.mark.os_agnostic
@pytest.mark.usefixtures("user_layer_in_tmp_path", "managed_traceback_state", "clear_config_cache")
def test_every_expected_exit_code_is_the_one_the_command_ends_with() -> None:
    expected = _expected_exit_codes()
    # What ``__main__`` hands the shell, for ``soundtouch_watchdog`` and ``python -m`` alike.
    ended = {arguments: {main(arguments.split(), services_factory=build_production)} for arguments in expected}

    assert expected == ended


@pytest.mark.os_linux
def test_the_install_cell_hands_a_checkout_path_with_a_space_over_as_one_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = _run_install_cell(tmp_path, monkeypatch, standin_body=_RECORDING_STANDIN)

    assert _recorded_invocations(tmp_path / "argv.log") == [
        ["-m", "pip", "install", "--quiet", "--upgrade", "uv"],
        ["-m", "uv", "pip", "install", "--python", sys.executable, "--upgrade", str(checkout.resolve())],
    ]


@pytest.mark.os_linux
def test_a_failed_install_fails_the_install_cell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(subprocess.CalledProcessError) as raised:
        _run_install_cell(tmp_path, monkeypatch, standin_body=_FAILING_STANDIN)

    assert raised.value.returncode == 3
