"""The status socket itself: who may open it, and callers that do not behave."""

from __future__ import annotations

import grp
import json
import os
import resource
import socket
import stat
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

import pytest
from api_world import NOW, SET_ENTRY, SPEAKER_B, Board, answers, stored_sample
from api_world import STATUS as API_STATUS
from wifi_samples import SPEAKER

from soundtouch_watchdog.adapters.api import SocketConfig, SocketRefusedError, StatusSocket
from soundtouch_watchdog.adapters.api.protocol import REQUEST_LIMIT
from soundtouch_watchdog.adapters.store.sqlite import WatchdogDb
from soundtouch_watchdog.application.live_status import LiveView

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

    from soundtouch_watchdog.adapters.api import Answers

STATUS = b'{"version": 1, "command": "status"}\n'


@pytest.fixture
def path() -> Iterator[Path]:
    # tmp_path is too long for a socket's address on some hosts.
    with TemporaryDirectory(prefix="stw-") as directory:
        yield Path(directory) / "api.sock"


def _socket(path: Path, world: Answers | None = None, **changed: Any) -> StatusSocket:
    fields: dict[str, Any] = {"path": path, "group": "", "max_connections": 8, "timeout_s": 5.0, **changed}
    return StatusSocket(SocketConfig(**fields), world or answers())


@contextmanager
def _open(path: Path, world: Answers | None = None, **changed: Any) -> Generator[StatusSocket]:
    served = _socket(path, world, **changed)
    served.open()
    try:
        yield served
    finally:
        served.close()


def _unconnected() -> socket.socket:
    caller = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    caller.settimeout(10)
    return caller


def _connect(path: Path) -> socket.socket:
    caller = _unconnected()
    caller.connect(str(path))
    return caller


def _rest(caller: socket.socket) -> bytes:
    held = b""
    while True:
        try:
            piece = caller.recv(65536)
        except ConnectionResetError:  # it was closed on us with something unread
            return held
        if not piece:
            return held
        held += piece


def _ask(path: Path, line: bytes = STATUS) -> dict[str, Any]:
    with _connect(path) as caller:
        caller.sendall(line)
        return json.loads(_rest(caller))


def _until(true: Any) -> None:
    end = time.monotonic() + 10
    while not true():
        assert time.monotonic() < end
        time.sleep(0.005)


def test_a_caller_gets_one_answer_and_the_end(path: Path) -> None:
    with _open(path):
        assert _ask(path)["data"]["site"] == "home"
        assert _ask(path)["ok"] is True


def test_a_request_may_arrive_in_pieces_and_end_without_a_line_end(path: Path) -> None:
    with _open(path):
        with _connect(path) as caller:
            for byte in STATUS:
                caller.sendall(bytes([byte]))
            assert json.loads(_rest(caller))["ok"] is True
        with _connect(path) as caller:
            caller.sendall(STATUS.rstrip())
            caller.shutdown(socket.SHUT_WR)
            assert json.loads(_rest(caller))["ok"] is True


def test_a_second_request_on_a_connection_is_not_answered(path: Path) -> None:
    with _open(path), _connect(path) as caller:
        caller.sendall(STATUS + STATUS)
        # One line, and the answer to the first: what came after it is not read into it.
        assert json.loads(_rest(caller))["ok"] is True


def test_a_caller_that_asks_nothing_gets_nothing(path: Path) -> None:
    with _open(path), _connect(path) as caller:
        caller.shutdown(socket.SHUT_WR)
        assert _rest(caller) == b""


def test_only_the_services_own_user_may_ask_unless_a_group_is_named(path: Path) -> None:
    before = os.umask(0)
    try:
        with _open(path):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        own = grp.getgrgid(os.getgid()).gr_name
        with _open(path, group=own):
            held = path.stat()
            assert (stat.S_IMODE(held.st_mode), held.st_gid) == (0o660, os.getgid())
    finally:
        os.umask(before)


def test_an_unknown_group_opens_nothing(path: Path) -> None:
    with pytest.raises(SocketRefusedError, match="no group 'nobody-has-this'"):
        _socket(path, group="nobody-has-this").open()
    assert not path.exists()


def test_a_group_that_is_not_ours_to_give_leaves_nothing_open(path: Path) -> None:
    ours = {os.getgid(), *os.getgroups()}
    foreign = next((each.gr_name for each in grp.getgrall() if each.gr_gid not in ours), None)
    if os.geteuid() == 0 or foreign is None:
        pytest.skip("root may give a file to any group")
    with pytest.raises(SocketRefusedError):
        _socket(path, group=foreign).open()
    assert not path.exists()


def test_a_socket_a_killed_process_left_is_replaced(path: Path) -> None:
    left = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    left.bind(str(path))
    left.close()
    with _open(path):
        assert _ask(path)["ok"] is True


def test_another_file_at_the_path_is_left_alone(path: Path) -> None:
    path.write_text("mine", encoding="utf-8")
    with pytest.raises(SocketRefusedError, match="not a socket"):
        _socket(path).open()
    assert path.read_text(encoding="utf-8") == "mine"


def test_a_link_at_the_path_is_not_followed(path: Path) -> None:
    path.symlink_to(path.with_name("elsewhere"))
    with pytest.raises(SocketRefusedError, match="not a socket"):
        _socket(path).open()
    assert path.is_symlink()


def test_a_socket_somebody_answers_on_is_left_to_them(path: Path) -> None:
    with _open(path):
        with pytest.raises(SocketRefusedError, match="another process answers"):
            _socket(path).open()
        assert _ask(path)["ok"] is True


@pytest.mark.parametrize("name", ["missing/api.sock", "x" * 200])
def test_a_path_that_cannot_be_opened_says_so(path: Path, name: str) -> None:
    with pytest.raises(SocketRefusedError, match="cannot open"):
        _socket(path.parent / name).open()


def test_a_socket_whose_thread_cannot_start_is_refused_and_closes_cleanly(path: Path) -> None:
    served = _socket(path)
    # More than an address space holds: the system gives no thread, as at its limit.
    before = threading.stack_size(1 << 47)
    try:
        with pytest.raises(SocketRefusedError):
            served.open()
    finally:
        threading.stack_size(before)
    served.close()
    assert not path.exists()


def test_a_close_takes_the_file_away_and_ends_the_thread(path: Path) -> None:
    with _open(path):
        assert any(thread.name == "api" for thread in threading.enumerate())
    assert not path.exists()
    _until(lambda: not any(thread.name == "api" for thread in threading.enumerate()))


def test_a_close_leaves_a_file_another_process_put_there(path: Path) -> None:
    served = _socket(path)
    served.open()
    path.unlink()
    path.write_text("theirs", encoding="utf-8")
    served.close()
    assert path.read_text(encoding="utf-8") == "theirs"


def test_a_request_past_the_limit_is_refused_without_waiting_for_its_end(path: Path) -> None:
    with _open(path), _connect(path) as caller:
        caller.sendall(b"x" * (REQUEST_LIMIT + 1))
        assert json.loads(_rest(caller))["error"]["code"] == "too_large"


def test_a_request_as_long_as_allowed_is_read(path: Path) -> None:
    line = STATUS.rstrip().ljust(REQUEST_LIMIT - 1) + b"\n"
    with _open(path):
        assert _ask(path, line)["ok"] is True


@pytest.mark.parametrize("drip", [False, True])
def test_a_caller_that_does_not_finish_is_let_go_in_time(path: Path, drip: bool) -> None:
    with _open(path, timeout_s=0.3), _connect(path) as caller:
        with suppress(BrokenPipeError):  # let go: a slow host may find it so at the first byte
            caller.sendall(STATUS[:5])
            end = time.monotonic() + 10
            while drip:
                time.sleep(0.05)  # each byte is in time, the whole is not
                caller.sendall(b" ")
                assert time.monotonic() < end
        assert _rest(caller) == b""


def test_callers_past_the_number_are_told_at_once_and_the_places_come_back(path: Path) -> None:
    # The two places are held until their callers leave: far longer than a caller here waits.
    with _open(path, max_connections=2, timeout_s=30):
        silent = [_connect(path) for _ in range(2)]
        with _connect(path) as third:
            assert json.loads(_rest(third))["error"]["code"] == "busy"
        for caller in silent:
            caller.close()
        for _ in range(3):
            assert _until_answered(path)["ok"] is True


def _until_answered(path: Path) -> dict[str, Any]:
    # A place is given back just after its caller saw the end.
    end = time.monotonic() + 10
    while True:
        with _connect(path) as caller:
            with suppress(BrokenPipeError):
                caller.sendall(STATUS)
            answer = json.loads(_rest(caller))
        if answer["ok"] or time.monotonic() > end:
            return answer


def test_a_caller_that_goes_away_or_reads_nothing_harms_nobody(path: Path) -> None:
    with _open(path, max_connections=2, timeout_s=0.3):
        for _ in range(20):
            # One turned away may be closed before it has sent anything.
            with _connect(path) as caller, suppress(BrokenPipeError):
                caller.sendall(STATUS)
        assert _until_answered(path)["ok"] is True


def test_a_long_answer_arrives_whole_and_a_caller_that_does_not_read_it_is_let_go(path: Path) -> None:
    speakers = tuple(replace(SPEAKER_B, name=f"{at:03}" + "x" * 1100) for at in range(180))
    world = answers(board=Board(LiveView(replace(API_STATUS, speakers=speakers))))
    assert len(world.answer(STATUS)) > 240_000  # more than the system holds for a caller that does not read
    with _open(path, world, max_connections=1, timeout_s=1.0), _connect(path) as deaf:
        deaf.sendall(STATUS)
        told = _until_answered(path)["data"]["speakers"]  # the only place came back
        assert [each["name"] for each in told] == [each.name for each in speakers]


def test_a_host_without_a_free_descriptor_is_waited_for_and_said_once(
    path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def warned() -> list[str]:
        return [r.getMessage() for r in caplog.records if "cannot take a caller" in r.getMessage()]

    with _open(path), _unconnected() as first, _unconnected() as second:
        with _no_free_descriptor():
            first.connect(str(path))  # the wait for a caller had its descriptor already
            second.connect(str(path))
            _until(warned)
            time.sleep(1.2)  # it has tried again by now
        second.sendall(STATUS)
        assert json.loads(_rest(second))["ok"] is True
        assert len(warned()) == 1


@contextmanager
def _no_free_descriptor() -> Generator[None]:
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    taken = [os.dup(0)]
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(taken[0] + 1, 256), hard))
    try:
        with suppress(OSError):
            while True:
                taken.append(os.dup(0))
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        for each in taken:
            os.close(each)


def test_a_caller_no_thread_can_be_had_for_is_told_busy_and_its_place_comes_back(path: Path) -> None:
    with _open(path, max_connections=1):
        # More than an address space holds: the system gives no thread, as at its limit.
        before = threading.stack_size(1 << 47)
        try:
            with _connect(path) as caller:
                assert json.loads(_rest(caller))["error"]["code"] == "busy"
        finally:
            threading.stack_size(before)
        assert _until_answered(path)["ok"] is True


@pytest.mark.os_linux
def test_a_socket_whose_owner_has_a_full_queue_is_left_to_it(path: Path) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as theirs:
        theirs.bind(str(path))
        theirs.listen(0)
        waiting: list[socket.socket] = []
        try:
            with pytest.raises(BlockingIOError):
                while len(waiting) < 10:
                    waiting.append(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
                    waiting[-1].setblocking(False)
                    waiting[-1].connect(str(path))
            with pytest.raises(SocketRefusedError, match="another process answers there"):
                _socket(path).open()
        finally:
            for each in waiting:
                each.close()
        assert path.exists()


def test_the_stored_samples_are_read_from_the_real_database(path: Path) -> None:
    database = path.with_name("watchdog.sqlite")
    taken = [stored_sample(ts) for ts in range(NOW - 600, NOW, 60)]
    with WatchdogDb.open(database) as db:
        db.write_round(taken)
        db.record_wifi_set([SET_ENTRY], read_at=NOW)
    world = answers(stored=lambda: WatchdogDb.open(database, read_only=True))
    with _open(path, world):
        (link,) = _ask(path, b'{"version": 1, "command": "wifi_now"}\n')["data"]["speakers"]
        assert (link["name"], link["signal_dbm"], link["sampled_at"]) == ("Speaker A", -61, NOW - 60)
        asked = b'{"version": 1, "command": "wifi_history", "device_id": "%s", "range": "30d"}\n'
        history = _ask(path, asked % SPEAKER.encode())["data"]
        assert sum(bucket["samples"] for bucket in history["buckets"]) == 10
        stranger = _ask(path, asked % b"F0F0000000FF")
        assert (stranger["error"]["code"], stranger["error"]["field"]) == ("bad_value", "device_id")
