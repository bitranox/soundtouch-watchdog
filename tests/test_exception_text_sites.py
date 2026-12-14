"""Every exception that becomes text in ``src/`` goes through the guarded helper.

An exception whose ``__str__`` or ``__repr__`` raises would turn a refusal (78) or a reported
failure into an uncaught crash at whatever site renders it with ``str(exc)``, an f-string or
``repr``. ``domain.text.exception_text`` / ``describe_exception`` are the one place that guards
against that, so this scan fails on a site that renders an exception directly - ``str()``,
``repr()``, ``format()`` or an f-string of one bound by ``except ... as`` or taken as a parameter
annotated with an exception type. It does not see ``%s`` logging arguments, ``.format(exc)``, or an
attribute or subscript of the exception (``exc.args[0]``); logging renders its arguments itself and
survives a raising ``__str__`` (probed through lib_log_rich in the round-10 review).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src" / "soundtouch_watchdog"
#: The helper itself is where an exception is allowed to become text.
_HELPER = _SRC / "domain" / "text.py"
#: An annotation naming an exception type: ``Exception``, ``BaseException``, ``OSError``, ...
_EXCEPTION_TYPE = re.compile(r"(?:\b|\.)(?:Base)?Exception\b|\w+Error\b")


def _renders(body: list[ast.stmt], name: str) -> list[int]:
    """Line numbers in ``body`` that turn the exception called ``name`` into text directly."""
    return [
        getattr(node, "lineno", 0)
        for statement in body
        for node in ast.walk(statement)
        if _is_text_call(node, name) or _is_formatted(node, name)
    ]


def _exception_parameters(function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    arguments = function.args
    every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
    return [
        argument.arg
        for argument in every
        if argument.annotation is not None and _EXCEPTION_TYPE.search(ast.unparse(argument.annotation))
    ]


def _sites(node: ast.AST) -> list[int]:
    if isinstance(node, ast.ExceptHandler) and node.name is not None:
        return _renders(node.body, node.name)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [line for name in _exception_parameters(node) for line in _renders(node.body, name)]
    return []


def _is_text_call(node: ast.AST, name: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"str", "repr", "format"}
        and any(isinstance(arg, ast.Name) and arg.id == name for arg in node.args)
    )


def _is_formatted(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.FormattedValue) and isinstance(node.value, ast.Name) and node.value.id == name


def scan(source: str) -> list[int]:
    """Every line in ``source`` that renders a caught exception without the guarded helper."""
    return sorted({line for node in ast.walk(ast.parse(source)) for line in _sites(node)})


def _source_files() -> list[Path]:
    return sorted(path for path in _SRC.rglob("*.py") if path != _HELPER)


def test_the_scan_finds_each_way_of_rendering_a_caught_exception() -> None:
    planted = (
        "try:\n    pass\nexcept ValueError as exc:\n    a = str(exc)\n"
        "try:\n    pass\nexcept OSError as error:\n    b = f'failed: {error}'\n"
        "try:\n    pass\nexcept Exception as e:\n    c = repr(e)\n"
        "try:\n    pass\nexcept Exception as e:\n    d = f'{e!r}'\n"
        "def refusal(exc: Exception) -> str:\n    return str(exc)\n"
        "def other(error: 'OSError', n: int) -> str:\n    return f'{error}: {n}'\n"
    )
    assert scan(planted) == [4, 8, 12, 16, 18, 20]


def test_the_scan_passes_the_guarded_helper_and_unrelated_text() -> None:
    clean = (
        "try:\n    pass\nexcept ValueError as exc:\n    a = exception_text(exc)\n"
        "    b = describe_exception(exc)\n    c = str(other)\n    d = f'{type(exc).__name__}'\n"
        "def counted(n: int, kind: str) -> str:\n    return f'{n} {kind}' + str(n)\n"
    )
    assert scan(clean) == []


def test_no_source_file_renders_a_caught_exception_outside_the_guarded_helper() -> None:
    files = _source_files()
    # A scan that read nothing would pass: require the package to be there in strength.
    assert len(files) > 100, f"only {len(files)} source files under {_SRC}"
    found = [
        f"{path.relative_to(_SRC.parent)}:{line}" for path in files for line in scan(path.read_text(encoding="utf-8"))
    ]
    assert not found, "render through domain.text.exception_text / describe_exception: " + ", ".join(found)


@pytest.mark.parametrize("path", [_HELPER])
def test_the_guarded_helper_exists_where_the_scan_exempts_it(path: Path) -> None:
    assert path.is_file()
    assert "def exception_text" in path.read_text(encoding="utf-8")
