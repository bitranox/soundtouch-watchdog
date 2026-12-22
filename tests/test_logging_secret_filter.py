"""A configured secret reaches no log sink, in a record's message or in the value of a field.

The tests run the real logging path: ``init_logging`` with the shipped ``[lib_log_rich]`` table,
payload limits included, then read back what the sinks are handed, from lib_log_rich's own ring
buffer. Only what that path cannot show (which record object is passed on) calls the filter itself.
"""

from __future__ import annotations

import ast
import json
import logging
import tomllib
from pathlib import Path
from types import MappingProxyType
from typing import Any, get_args
from urllib.parse import quote

import httpx2
import lib_log_rich.runtime
import pytest
from lib_layered_config import Config
from pydantic import BaseModel, SecretStr

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.email.config import EmailConfig
from soundtouch_watchdog.adapters.logging.record_text import MAX_VALUES
from soundtouch_watchdog.adapters.logging.secret_filter import SECRET_SETTINGS, SecretFilter, secret_forms
from soundtouch_watchdog.adapters.logging.setup import init_logging
from soundtouch_watchdog.domain.text import describe_exception, scrubbed_traceback

pytestmark = pytest.mark.os_agnostic

_SRC = Path(__file__).resolve().parent.parent / "src" / "soundtouch_watchdog"
_LOGGING_TOML = _SRC / "adapters" / "config" / "defaultconfig.d" / "90-logging.toml"

#: Found nowhere else in the process, so any hit is this leak.
_SECRET = "Fake-Pw-3c7a19e5d0b8"
_PASSWORD = "email.smtp_password"
_HEARTBEAT = "watchdog.heartbeat.secret_url"
_LOGGER = logging.getLogger("soundtouch_watchdog.test_secret_filter")

#: Spelled out rather than read from SECRET_SETTINGS, so a path dropped there fails here.
_SECRET_PATHS = (_PASSWORD, "watchdog.admin.password", _HEARTBEAT, "watchdog.ntfy.token")


class _Recorder(logging.Handler):
    """A second handler beside lib_log_rich's, as pytest's caplog is one."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _nested(path: str, value: object) -> dict[str, Any]:
    """``{"a": {"b": value}}`` for ``"a.b"``."""
    tree: Any = value
    for name in reversed(path.split(".")):
        tree = {name: tree}
    return tree


def _start_logging(path: str = _PASSWORD, value: object = _SECRET) -> None:
    table = tomllib.loads(_LOGGING_TOML.read_text(encoding="utf-8"))["lib_log_rich"]
    init_logging(Config({**_nested(path, value), "lib_log_rich": table}, {}))


def _events() -> list[dict[str, Any]]:
    lib_log_rich.runtime.flush()
    return json.loads(lib_log_rich.runtime.dump(dump_format="json"))


def _logged(message: str, *args: object, **extra: object) -> dict[str, Any]:
    """Log one error and return the event the sinks were handed for it."""
    _LOGGER.error(message, *args, extra=extra)
    [event] = _events()
    return event


def _raised(message: str) -> RuntimeError:
    try:
        raise RuntimeError(message)
    except RuntimeError as exc:
        return exc


def _secret_fields(model: type[BaseModel], prefix: str) -> list[str]:
    """The dotted path of every ``SecretStr`` setting under ``model``, nested models included."""
    paths: list[str] = []
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            paths.extend(_secret_fields(annotation, f"{prefix}{name}."))
        elif SecretStr in (annotation, *get_args(annotation)):
            paths.append(f"{prefix}{name}")
    return paths


def test_the_secret_settings_are_every_secret_the_settings_models_hold() -> None:
    held = _secret_fields(EmailConfig, "email.") + _secret_fields(WatchdogSettings, "watchdog.")
    assert sorted(held) == sorted(_SECRET_PATHS) == sorted(SECRET_SETTINGS)


@pytest.mark.parametrize("path", _SECRET_PATHS)
def test_a_failing_pass_record_masks_the_secret_and_keeps_the_text_around_it(path: str) -> None:
    _start_logging(path)
    exc = _raised(f"login refused for {_SECRET} by the relay")
    described = describe_exception(exc)

    event = _logged(
        "site pass failed (%d in a row): %s",
        1,
        described,
        error=described,
        pass_error=described,
        pass_traceback=scrubbed_traceback(exc),
    )

    masked = "RuntimeError: login refused for *** by the relay"
    assert event["message"] == f"site pass failed (1 in a row): {masked}"
    assert event["extra"]["error"] == masked
    assert event["extra"]["pass_error"] == masked
    assert event["extra"]["pass_traceback"].rstrip().endswith(masked), "the whole traceback must fit the shipped cap"


def test_a_secret_lying_across_the_length_cut_leaves_no_part_of_itself() -> None:
    long_secret = "Fake-" + "0123456789" * 5
    _start_logging(value=long_secret)
    event = _logged("failure", error="x" * 480 + long_secret + "y" * 200)
    assert event["extra"]["error"].startswith("x" * 480 + "***y")
    assert "Fake-" not in event["extra"]["error"]


# Each secret is chosen so that only the form under test matches the text shown: the plain, repr and
# bytes repr of an ASCII secret without a backslash are one and the same text.
@pytest.mark.parametrize(
    ("configured", "shown"),
    [
        pytest.param(" Fake-tok-99887 ", " Fake-tok-99887 ", id="as configured"),
        pytest.param(" Fake-p\\ss ", "Fake-p\\ss", id="stripped"),
        pytest.param("Fake-p\u00e4\\ss", repr("Fake-p\u00e4\\ss")[1:-1], id="repr"),
        pytest.param("Fake-p\u00e4ssword", repr("Fake-p\u00e4ssword".encode())[2:-1], id="repr of the bytes"),
        pytest.param("Fake-p/s s&d", quote("Fake-p/s s&d", safe=""), id="percent-encoded"),
        pytest.param("Fake-p/s s&d", "Fake-p%2fs%20s%26d", id="percent-encoded in lower case"),
        pytest.param('Fake-"p\u00e4\\s', json.dumps('Fake-"p\u00e4\\s')[1:-1], id="JSON"),
        pytest.param('Fake-"p\u00e4\\s', 'Fake-\\"p\u00e4\\\\s', id="JSON with its Unicode kept"),
        pytest.param('Fake-"<p\u00e4>', 'Fake-\\"<p\u00e4>', id="JSON with only its quote escaped"),
        pytest.param("Fake-<p&s>", r"Fake-\u003cp\u0026s\u003e", id="JSON as Go writes it"),
        pytest.param(90817263, "90817263", id="a number"),
    ],
)
def test_every_form_a_library_shows_a_secret_in_is_masked(configured: object, shown: str) -> None:
    _start_logging(value=configured)
    event = _logged("refused [%s]", shown, error=f"refused [{shown}]")
    assert event["message"] == "refused [***]"
    assert event["extra"]["error"] == "refused [***]"


@pytest.mark.parametrize(
    "shown", ["/ping/fake-3c7a19e5?key=fake-1", "https://hc.example/ping/fake-3c7a19e5?key=fake-1"]
)
def test_the_heartbeat_url_is_masked_whole_and_by_its_path_alone(shown: str) -> None:
    _start_logging(_HEARTBEAT, "https://hc.example/ping/fake-3c7a19e5?key=fake-1")
    assert _logged("404 for %s", shown)["message"] == "404 for ***"


@pytest.mark.parametrize(
    ("configured", "whole", "target"),
    [
        (
            "https://hc.example/ping/k\u00fc/fake-3c7a 19",
            "https://hc.example/ping/k%C3%BC/fake-3c7a%2019",
            "/ping/k%C3%BC/fake-3c7a%2019",
        ),
        (
            "https://HC.example/p(1)/fake?k=\u00e4 b",
            "https://hc.example/p(1)/fake?k=%C3%A4%20b",
            "/p(1)/fake?k=%C3%A4%20b",
        ),
    ],
    ids=["path", "query"],
)
def test_the_heartbeat_url_is_masked_as_the_http_client_sends_it(configured: str, whole: str, target: str) -> None:
    sent = httpx2.URL(configured)
    assert (str(sent), sent.raw_path.decode()) == (whole, target), "what the client really sends"
    _start_logging(_HEARTBEAT, configured)
    assert _logged("404 for %s", whole, error=f"404 for {target}!")["message"] == "404 for ***"
    lib_log_rich.runtime.shutdown()
    _start_logging(_HEARTBEAT, configured)
    assert _logged("404", error=f"404 for {target}!")["extra"]["error"] == "404 for ***!"


@pytest.mark.parametrize(
    "url",
    ["http://[fake-3c7a19e5/ping", "http://hc.example:abc/fake-3c7a19e5"],
    ids=["refused by the standard library", "refused by the HTTP client"],
)
def test_a_heartbeat_url_that_cannot_be_parsed_is_still_masked_as_written(url: str) -> None:
    _start_logging(_HEARTBEAT, url)
    assert _logged(f"bad url {url}")["message"] == "bad url ***"


def test_a_secret_that_starts_another_does_not_leave_the_rest_of_the_longer_one() -> None:
    settings = {"email": {"smtp_password": "Fake-abc"}, "watchdog": {"admin": {"password": "Fake-abc-longer"}}}
    init_logging(Config(settings, {}))
    assert _logged("refused Fake-abc-longer and Fake-abc")["message"] == "refused *** and ***"


def test_a_filter_given_its_texts_in_any_order_masks_the_longest_first() -> None:
    record = logging.makeLogRecord({"msg": "refused Fake-abc-longer"})
    assert SecretFilter(["Fake-abc", "Fake-abc-longer"]).filter(record).getMessage() == "refused ***"


@pytest.mark.parametrize(
    "echoed",
    [
        f"{_SECRET[:9]}\x00{_SECRET[9:]}",
        f"{_SECRET[:9]}\n{_SECRET[9:]}",
        f"{_SECRET[:9]}\r\n\x1b\t{_SECRET[9:]}",
        "\u200b".join(_SECRET),
        "\n".join(_SECRET),
    ],
    ids=["NUL", "line break", "run of breaks", "zero-width spaces", "a line break after every character"],
)
def test_a_control_character_inside_an_echoed_secret_does_not_hide_it(echoed: str) -> None:
    _start_logging()
    event = _logged("refused [%s]", echoed, error=f"refused [{echoed}]")
    assert event["message"] == "refused [***]"
    assert event["extra"]["error"] == "refused [***]"


@pytest.mark.parametrize(
    "secret", ["Fake\t-pw-1", "Fake\r\n-pw-1", "Fake\u00ad-pw-1"], ids=["tab", "CRLF", "soft hyphen"]
)
def test_a_secret_that_holds_a_control_character_is_masked_as_written_and_cleaned(secret: str) -> None:
    _start_logging(value=secret)
    event = _logged("refused [%s] [%s]", secret, "Fake-pw-1", pass_traceback=f"line\nrefused [{secret}]")
    assert event["message"] == "refused [***] [***]"
    assert event["extra"]["pass_traceback"] == "line\nrefused [***]"


def test_a_field_of_more_values_than_are_searched_is_masked_whole() -> None:
    """Forty lists in all, each holding the next one twice: 2 to the 40th values to walk through."""
    _start_logging()
    shared: list[object] = [_SECRET]
    for _ in range(40):
        shared = [shared, shared]
    event = _logged("failure", shared=shared, error="kept")
    assert event["extra"]["shared"] == "***"
    assert event["extra"]["error"] == "kept"


def test_a_field_is_searched_up_to_the_bound_and_masked_whole_beyond_it() -> None:
    def shown(members: int) -> Any:
        record = logging.makeLogRecord({"msg": "x", "found": [_SECRET, *["ok"] * (members - 1)]})
        return SecretFilter((_SECRET,)).filter(record).__dict__["found"]

    # The list itself is a value too.
    assert shown(MAX_VALUES - 1) == ["***", *["ok"] * (MAX_VALUES - 2)]
    assert shown(MAX_VALUES) == "***"


def test_a_secret_nested_in_any_container_is_masked() -> None:
    _start_logging()
    text = f"a {_SECRET} b"
    fields = {
        "mapping": MappingProxyType({"outer": {_SECRET: text}}),
        "list": [1, [text]],
        "tuple": (None, text),
        "set": {text},
        "frozen": frozenset({text}),
        "deep": {"a": {"b": {"c": {"d": [text]}}}},
    }
    event = _logged("failure", **fields)
    assert _SECRET not in json.dumps(event)
    extra = event["extra"]
    assert extra["mapping"] == {"outer": {"***": "a *** b"}}
    assert extra["list"] == [1, ["a *** b"]]
    assert extra["tuple"] == [None, "a *** b"]
    assert "a *** b" in str(extra["set"])
    assert "a *** b" in str(extra["frozen"])
    assert "a *** b" in str(extra["deep"])


def test_a_field_keeps_its_name_when_the_secret_is_a_word_in_it() -> None:
    """The code that logs chose the name, and journal queries and scrub patterns select by it."""
    _start_logging(value="pass")
    event = _logged("done", pass_findings=2, pass_note="refused pass")
    assert event["extra"]["pass_findings"] == 2
    assert event["extra"]["pass_note"] == "refused ***"


@pytest.mark.parametrize("value", ["", "     ", "abc", 123, None, True, ["Fake-abcd"], {"a": "Fake-abcd"}])
def test_a_blank_or_very_short_or_non_text_secret_is_not_replaced(value: object) -> None:
    _start_logging(value=value)
    text = "a     b xabc 123 True None Fake-abcd"
    assert _logged(text)["message"] == text


def test_a_form_of_exactly_the_shortest_length_is_replaced() -> None:
    _start_logging(value="fk-1")
    assert _logged("refused fk-1")["message"] == "refused ***"


def test_a_secret_that_is_not_valid_unicode_does_not_stop_logging_from_starting() -> None:
    """An environment variable holding a non-UTF-8 byte reaches Python as a lone surrogate."""
    secret = b"Fake-pw-\xe9-x".decode("utf-8", "surrogateescape")
    _start_logging(value=secret)
    assert _logged("started")["message"] == "started"
    assert repr(secret)[1:-1] in secret_forms(Config(_nested(_PASSWORD, secret), {}))


def test_a_heartbeat_url_that_is_not_valid_unicode_does_not_stop_logging_from_starting() -> None:
    url = "http://hc.example/fake-3c7a19e5\udce9"
    assert url in secret_forms(Config(_nested(_HEARTBEAT, url), {}))


def test_an_operators_scrub_pattern_for_a_field_stays_in_force(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_SCRUB_PATTERNS", "pass_traceback=relay")
    _start_logging()
    event = _logged("failure", pass_traceback=f"relay refused {_SECRET}", error=f"relay refused {_SECRET}")
    assert event["extra"]["pass_traceback"] == "***"
    assert event["extra"]["error"] == "relay refused ***"


def test_a_record_without_a_secret_reaches_the_sinks_as_it_was_logged() -> None:
    _start_logging()
    event = _logged("%d%% of %s", 5, "all", error="the relay hung up", counts={"ok": 3}, port=25)
    assert event["message"] == "5% of all"
    assert event["extra"]["error"] == "the relay hung up"
    assert event["extra"]["counts"] == {"ok": 3}
    assert event["extra"]["port"] == 25


def test_a_record_without_a_secret_is_passed_on_as_the_same_object() -> None:
    fields = {"error": ["hung up", {"a": ("b",)}], "port": 25}
    record = logging.makeLogRecord({"msg": "refused %s", "args": ("x",), **fields})
    before = dict(record.__dict__)
    assert SecretFilter((_SECRET,)).filter(record) is record
    assert all(record.__dict__[name] is value for name, value in before.items())


def test_another_handler_still_sees_the_record_as_it_was_logged() -> None:
    _start_logging()
    recorder = _Recorder()
    logging.getLogger().addHandler(recorder)
    details = {"error": _SECRET}
    event = _logged("refused %s", _SECRET, details=details)
    [record] = recorder.records
    assert event["message"] == "refused ***", "control: the sinks get the masked copy"
    assert (record.msg, record.args) == ("refused %s", (_SECRET,))
    assert record.__dict__["details"] is details
    assert details == {"error": _SECRET}


def test_a_secret_broken_over_two_lines_of_a_traceback_is_masked_and_the_other_lines_kept() -> None:
    _start_logging()
    text = f"Traceback:\n  line 1\nrefused {_SECRET[:9]}\n{_SECRET[9:]}\nend"
    assert _logged("failure", pass_traceback=text)["extra"]["pass_traceback"] == (
        "Traceback:\n  line 1\nrefused ***\nend"
    )


def test_the_line_breaks_around_a_secret_still_part_the_words() -> None:
    _start_logging()
    assert _logged(f"refused\n{_SECRET}\nby the relay")["message"] == "refused *** by the relay"


def test_a_percent_sign_beside_a_masked_secret_is_not_read_as_a_format() -> None:
    _start_logging()
    assert _logged("100%% of %s", f"{_SECRET} %s")["message"] == "100% of *** %s"


def test_a_message_that_does_not_render_is_passed_on_unchanged_when_it_holds_no_secret() -> None:
    _start_logging()
    record = _LOGGER.makeRecord(
        _LOGGER.name, logging.ERROR, __file__, 1, "%d speakers", ("no number",), None, extra={"error": "kept"}
    )
    # Handed to the bridge alone: pytest's own handler on the root logger raises on such a record.
    lib_log_rich.runtime.attach_std_logging().handle(record)
    [event] = _events()
    assert event["message"].startswith("%d speakers [formatting failed:")
    assert event["extra"]["error"] == "kept"
    assert SecretFilter((_SECRET,)).filter(record) is record


def test_a_secret_beside_a_message_that_does_not_render_is_masked() -> None:
    _start_logging()
    record = _LOGGER.makeRecord(
        _LOGGER.name, logging.ERROR, __file__, 1, f"{_SECRET} %d", ("no number",), None, extra={"error": _SECRET}
    )
    lib_log_rich.runtime.attach_std_logging().handle(record)
    [event] = _events()
    assert event["message"].startswith("*** %d [formatting failed:")
    assert event["extra"]["error"] == "***"


def test_the_arguments_of_a_message_that_does_not_render_are_masked_and_it_fails_as_before() -> None:
    record = logging.makeLogRecord({"msg": "%d speakers", "args": (_SECRET,)})
    masked = SecretFilter((_SECRET,)).filter(record)
    assert (masked.msg, masked.args) == ("%d speakers", ("***",))
    with pytest.raises(TypeError, match="%d"):
        masked.getMessage()


def test_a_field_that_cannot_be_walked_is_masked_whole_and_the_record_kept() -> None:
    _start_logging()
    endless: list[object] = [_SECRET]
    endless.append(endless)
    event = _logged("failure", endless=endless, error="kept")
    assert event["extra"]["endless"] == "***"
    assert event["extra"]["error"] == "kept"


def test_starting_logging_again_replaces_the_filter() -> None:
    _start_logging(value="Fake-first-1")
    lib_log_rich.runtime.shutdown()
    _start_logging(value="Fake-second-2")
    assert _logged("Fake-first-1 Fake-second-2")["message"] == "Fake-first-1 ***"
    filters = [entry for handler in logging.getLogger().handlers for entry in handler.filters]
    assert len([entry for entry in filters if isinstance(entry, SecretFilter)]) == 1


def test_no_filter_is_added_when_no_secret_is_configured() -> None:
    init_logging(Config({}, {}))
    filters = [entry for handler in logging.getLogger().handlers for entry in handler.filters]
    assert not [entry for entry in filters if isinstance(entry, SecretFilter)]


def test_the_package_logs_no_exc_info() -> None:
    """lib_log_rich renders ``exc_info`` itself, after the filter, so a traceback goes in a field."""
    calls = [
        (path.name, node)
        for path in sorted(_SRC.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
    ]
    methods = [node.func.attr for _, node in calls if isinstance(node.func, ast.Attribute)]
    assert methods.count("error") > 10, "control: the scan must find the logging calls"
    assert [name for name, node in calls if any(word.arg == "exc_info" for word in node.keywords)] == []
    assert "exception" not in methods
