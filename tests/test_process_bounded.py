"""run_bounded: a command's output is kept up to a cap and its run up to a bound, proven on real children.

Every child is a real ``#!/bin/sh`` program in ``tmp_path``: the caps and the bound are about what a
pipe and a process do, which a recording runner cannot show.
"""

from __future__ import annotations

import io
import os
import signal
import time
import tracemalloc
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters.process import NOT_FOUND, OVER_CAP, TIMED_OUT, OutputCaps, run_bounded
from soundtouch_watchdog.domain.shell import RunEnd

pytestmark = pytest.mark.os_linux


def _program(tmp_path: Path, body: str, name: str = "child") -> str:
    path = tmp_path / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_what_a_command_prints_and_its_exit_code_come_back(tmp_path: Path) -> None:
    child = _program(tmp_path, "echo out; echo err >&2; exit 3")
    result = run_bounded([child], timeout_s=10)
    assert (result.returncode, result.stdout, result.stderr) == (3, "out\n", "err\n")


def test_output_exactly_at_the_cap_is_kept_whole(tmp_path: Path) -> None:
    child = _program(tmp_path, "printf '%01000d' 0")
    result = run_bounded([child], timeout_s=10, caps=OutputCaps(stdout=1000))
    assert (result.returncode, result.stdout) == (0, "0" * 1000)


def test_one_byte_past_the_stdout_cap_stops_the_command(tmp_path: Path) -> None:
    child = _program(tmp_path, "printf '%01001d' 0")
    result = run_bounded([child], timeout_s=10, caps=OutputCaps(stdout=1000))
    assert (result.returncode, result.stdout) == (OVER_CAP, "")
    assert result.stderr == f"{child}: output over the cap (stdout, 1000 bytes)"


def test_one_byte_past_the_stderr_cap_stops_the_command(tmp_path: Path) -> None:
    child = _program(tmp_path, "printf '%01001d' 0 >&2")
    result = run_bounded([child], timeout_s=10, caps=OutputCaps(stderr=1000))
    assert result.returncode == OVER_CAP
    assert result.stderr == f"{child}: output over the cap (stderr, 1000 bytes)"


#: 16 MiB, far past either cap: a runner that ignores the caps reads all of it and exits 0, never an
#: endless stream, which such a runner would buffer until the timeout.
FLOOD = "head -c 16777216 /dev/zero"


@pytest.mark.parametrize("redirect", ["", ">&2"], ids=["stdout", "stderr"])
def test_a_flood_of_output_is_stopped_at_the_cap_long_before_the_timeout(tmp_path: Path, redirect: str) -> None:
    child = _program(tmp_path, f"{FLOOD} {redirect}")
    started = time.monotonic()
    result = run_bounded([child], timeout_s=30)
    assert result.returncode == OVER_CAP
    assert time.monotonic() - started < 5


def test_a_command_that_never_answers_is_cut_off_at_the_timeout(tmp_path: Path) -> None:
    child = _program(tmp_path, "exec sleep 60")
    started = time.monotonic()
    result = run_bounded([child], timeout_s=1)
    assert (result.returncode, result.stdout, result.stderr) == (TIMED_OUT, "", f"{child}: no answer within 1 s")
    assert time.monotonic() - started < 10


def test_a_command_that_closes_its_output_and_runs_on_is_cut_off_at_the_timeout(tmp_path: Path) -> None:
    # Both pipes end at once, so only a bounded wait for the exit keeps the bound.
    child = _program(tmp_path, "exec >&- 2>&-\nexec sleep 60")
    started = time.monotonic()
    result = run_bounded([child], timeout_s=1)
    assert result.returncode == TIMED_OUT
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("body", ["exec sleep 60", f"{FLOOD}\nexec sleep 60"], ids=["timeout", "over-cap"])
def test_a_command_that_was_cut_off_is_not_left_running(tmp_path: Path, body: str) -> None:
    pid_file = tmp_path / "pid"
    child = _program(tmp_path, f"echo $$ > {pid_file}\n{body}")
    run_bounded([child], timeout_s=1)
    pid = int(pid_file.read_text(encoding="utf-8"))
    alive = Path(f"/proc/{pid}").exists()
    if alive:
        os.kill(pid, signal.SIGKILL)
    assert not alive


def test_a_missing_program_is_exit_code_127(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing")
    result = run_bounded([missing], timeout_s=5)
    assert (result.returncode, result.stderr) == (NOT_FOUND, f"{missing}: command not found")


@pytest.mark.parametrize(
    ("body", "timeout_s", "end", "returncode"),
    [
        ("exit 3", 10, RunEnd.EXITED, 3),
        # The program's own 124, 125 and 127 are its own exit statuses, not how the runner cut it off.
        ("exit 124", 10, RunEnd.EXITED, 124),
        ("exit 127", 10, RunEnd.EXITED, 127),
        ("exec sleep 60", 1, RunEnd.TIMED_OUT, TIMED_OUT),
        ("head -c 16777216 /dev/zero", 10, RunEnd.OVER_CAP, OVER_CAP),
    ],
    ids=["exited", "own-124", "own-127", "timed-out", "over-cap"],
)
def test_each_result_says_how_the_run_ended_beside_its_exit_code(
    tmp_path: Path, body: str, timeout_s: float, end: RunEnd, returncode: int
) -> None:
    result = run_bounded([_program(tmp_path, body)], timeout_s=timeout_s)
    assert (result.end, result.returncode) == (end, returncode)


def test_a_missing_program_ends_as_not_found(tmp_path: Path) -> None:
    result = run_bounded([str(tmp_path / "missing")], timeout_s=5)
    assert (result.end, result.returncode) == (RunEnd.NOT_FOUND, NOT_FOUND)


def test_a_program_that_cannot_be_started_raises_as_run_command_does(tmp_path: Path) -> None:
    path = tmp_path / "child"
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(PermissionError):
        run_bounded([str(path)], timeout_s=5)


def test_the_command_keeps_this_process_environment_and_gets_the_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STW_BOUNDED_KEPT", "kept")
    child = _program(tmp_path, 'echo "$STW_BOUNDED_KEPT $STW_BOUNDED_SET"')
    result = run_bounded([child], env_overrides={"STW_BOUNDED_SET": "set"}, timeout_s=10)
    assert result.stdout == "kept set\n"


def test_the_command_never_sees_the_watchdog_s_own_settings_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Inherited from the watchdog's own environment: a command needs none of its settings.
    monkeypatch.setenv("SOUNDTOUCH_WATCHDOG___WATCHDOG__NTFY__TOKEN", "example-token")
    child = _program(tmp_path, 'echo "[${SOUNDTOUCH_WATCHDOG___WATCHDOG__NTFY__TOKEN-unset}]"')
    assert run_bounded([child], timeout_s=10).stdout == "[unset]\n"


def _peak(argv: list[str], *, returncode: int) -> int:
    tracemalloc.start()
    try:
        result = run_bounded(argv, timeout_s=30)
        assert result.returncode == returncode
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_a_running_child_holds_no_buffered_reader_beside_the_capped_output(tmp_path: Path) -> None:
    # The output is read from the descriptors: a buffered reader per pipe (io.DEFAULT_BUFFER_SIZE
    # each) would be held unused for every child running at once, as many as the sampler's waves.
    program = _program(tmp_path, "echo hi", "quiet")
    _peak([program], returncode=0)
    assert _peak([program], returncode=0) < 2 * io.DEFAULT_BUFFER_SIZE


def test_memory_stays_at_the_cap_whatever_the_command_prints(tmp_path: Path) -> None:
    # A quiet command measures what starting a child costs; 1 MiB and 64 MiB of output both stop
    # at the cap, so neither adds more than the cap to it, nor differs from the other.
    quiet = _peak([_program(tmp_path, "echo hi", "quiet")], returncode=0)
    small = _peak([_program(tmp_path, "head -c 1048576 /dev/zero", "small")], returncode=OVER_CAP)
    large = _peak([_program(tmp_path, "head -c 67108864 /dev/zero", "large")], returncode=OVER_CAP)
    cap = OutputCaps().stdout
    assert large - quiet < 2 * cap
    assert abs(large - small) < cap // 2
