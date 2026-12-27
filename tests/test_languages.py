"""The shipped languages: each file can be read, is complete in form, and travels with the package."""

from __future__ import annotations

import logging
import re
from datetime import UTC, date
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters import languages
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, serve_config
from soundtouch_watchdog.adapters.languages import read_words, words_of, words_or_english
from soundtouch_watchdog.application.mail_preview import PreviewContext, Sample, sample_messages
from soundtouch_watchdog.domain.changeable import CHANGEABLE, SettingType, ValueRefusedError, checked_value
from soundtouch_watchdog.domain.spoken import ENGLISH, CatalogueError, Language
from soundtouch_watchdog.domain.spoken_message import spoken

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.os_agnostic

FILES = sorted(Path(languages.__file__).parent.glob("*.toml"))
_CONTEXT = PreviewContext(site="home", host="pi", now=1_796_360_400, tz=UTC, account_ending_chars=4)


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_each_shipped_file_is_a_language_and_can_be_read(path: Path) -> None:
    words = words_of(Language(path.stem))
    assert words.language is Language(path.stem)
    assert words.texts


def test_every_language_that_can_be_set_has_its_file() -> None:
    assert {path.stem for path in FILES} == {language.value for language in Language} - {Language.EN.value}


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_every_file_says_the_same_texts(path: Path) -> None:
    german, words = words_of(Language.DE), words_of(Language(path.stem))
    # One value of a template may have words of its own in one language ("1 December" in French): the
    # others say it by the template.
    own = {text for text in words.texts.keys() - german.texts.keys() if german.recognised(text) is not None}
    assert words.texts.keys() - own == german.texts.keys()
    assert words.nouns.keys() == german.nouns.keys()


def test_the_first_day_of_a_month_is_an_ordinal_in_french() -> None:
    french = words_of(Language.FR)
    firsts = [f"{date(2026, month, 1):%A} 1 {date(2026, month, 1):%B}" for month in range(1, 13)]
    assert all(" 1er " in french.sentence(day) for day in firsts)
    assert french.sentence("Tuesday 1 December").casefold() == f"mardi 1er d{chr(0xE9)}cembre"
    assert french.sentence("11 December") == f"11 d{chr(0xE9)}cembre"


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
@pytest.mark.parametrize("sample", sample_messages(_CONTEXT), ids=lambda sample: sample.name)
def test_every_sentence_of_the_sample_mails_is_said(path: Path, sample: Sample) -> None:
    assert spoken(sample.message, words_of(Language(path.stem))).left == 0


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
@pytest.mark.parametrize("label", ["events", "channel", "strong", "weak"])
def test_a_label_fits_the_narrow_column_of_the_charts(path: Path, label: str) -> None:
    # The column is 44 px wide on a phone.
    assert len(words_of(Language(path.stem)).sentence(label)) <= 8


def test_english_needs_no_file() -> None:
    assert words_of(Language.EN) is ENGLISH


def test_a_language_is_read_once() -> None:
    assert words_of(Language.DE) is words_of(Language.DE)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ('decimal = ","\n[texts]\n"a" = "b"\n', "nouns"),
        ('decimal = ","\nmore = 1\n[nouns]\n[texts]\n', "more"),
        ('decimal = ","\n[nouns]\n[texts]\n"{x} is" = "ist"\n', "placeholders"),
        ("decimal = \n", "line 1"),
    ],
)
def test_a_damaged_file_is_refused_with_its_name(tmp_path: Path, text: str, why: str) -> None:
    path = tmp_path / "de.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(CatalogueError, match=rf"(?s)de\.toml.*{why}"):
        read_words(Language.DE, path)


def test_a_files_decimal_sign_is_used(tmp_path: Path) -> None:
    path = tmp_path / "de.toml"
    path.write_text('decimal = ","\n[nouns]\n[texts]\n"{x:d} h" = "{x} Std."\n', encoding="utf-8")
    assert read_words(Language.DE, path).sentence("7.5 h") == "7,5 Std."


def test_the_files_are_named_in_the_wheel() -> None:
    project = (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert '"src/soundtouch_watchdog/adapters/languages/*.toml"' in project


def test_messages_are_english_until_a_language_is_set() -> None:
    assert serve_config(WatchdogSettings(), notifiers=("email",)).words is ENGLISH


def test_the_loop_runs_on_the_words_of_the_language_that_is_set() -> None:
    settings = WatchdogSettings.model_validate({"messages": {"language": "de"}})
    assert serve_config(settings, notifiers=("email",)).words is words_of(Language.DE)


@pytest.mark.parametrize("value", ["", "DE", "german", "de_AT", "pt", None, 1, ["de"]])
def test_no_other_language_is_taken(value: object, refuses: Callable[[object], str]) -> None:
    assert re.search(r"messages\.language", refuses({"messages": {"language": value}}))
    with pytest.raises(ValueRefusedError, match=r"must be one of en, de, es, fr, it, ru"):
        checked_value("messages.language", value)


@pytest.fixture
def refuses() -> Callable[[object], str]:
    def refusal(settings: object) -> str:
        with pytest.raises(ValueError, match="validation error") as caught:
            WatchdogSettings.model_validate(settings)
        return str(caught.value)

    return refusal


def test_the_language_can_be_changed_while_the_watchdog_runs() -> None:
    setting = CHANGEABLE["messages.language"]
    assert (setting.type, setting.allowed) == (SettingType.LANGUAGE, tuple(language.value for language in Language))
    assert checked_value("messages.language", "de") == "de"


@pytest.mark.parametrize("damage", [CatalogueError("damaged"), FileNotFoundError("gone")], ids=["damaged", "missing"])
def test_a_language_whose_file_cannot_be_used_is_english_and_logged(
    damage: Exception, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_language: Language) -> None:
        raise damage

    monkeypatch.setattr(languages, "words_of", broken)
    with caplog.at_level(logging.ERROR):
        assert words_or_english(Language.DE) is ENGLISH
    assert "every message is sent in English" in caplog.text


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_no_translation_holds_a_character_a_page_would_read_as_markup(path: Path) -> None:
    # The pages put these words between their tags as they stand.
    words = words_of(Language(path.stem))
    said = [*words.texts.values(), *(form for forms in words.nouns.values() for form in forms.values())]
    assert not [text for text in said if re.search(r"[<>&]", text)]
