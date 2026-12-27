"""A finished English text said in another language: what is recognised, what stays as it is."""

from __future__ import annotations

import re
import time

import pytest

from soundtouch_watchdog.domain.spoken import ENGLISH, CatalogueError, Language, Words

GERMAN = Words(
    language=Language.DE,
    texts={
        "since": "seit",
        "speaks HTTP, not HTTPS": "spricht HTTP, nicht HTTPS",
        "{name} does not answer": "{name} antwortet nicht",
        "{name} does not answer: {why:s}": "{name} antwortet nicht: {why}",
        "no login on {name}": "auf {name} keine Anmeldung",
        "{count:n} of {all:n} buttons are empty": "von {all} Tasten sind {count} leer",
        "took {seconds:d} s": "hat {seconds} s gedauert",
        "a reason; with a semicolon": "ein Grund; mit Strichpunkt",
        "since; since": "seit jeher",
        "{what:s} on {name}": "{what} bei {name}",
        "{{braces}} around {name}": "{{Klammern}} um {name}",
    },
    nouns={"alert": {"one": "Alarm", "other": "Alarme"}},
    decimal=",",
)
RUSSIAN = Words(language=Language.RU, texts={}, nouns={"alert": {"one": "A1", "few": "A2", "many": "A5"}}, decimal=",")
FRENCH = Words(language=Language.FR, texts={}, nouns={"alert": {"one": "alerte", "other": "alertes"}}, decimal=",")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("english", "german"),
    [
        ("since", "seit"),
        ("Kitchen does not answer", "Kitchen antwortet nicht"),
        ("3 of 6 buttons are empty", "von 6 Tasten sind 3 leer"),
        ("took 1.5 s", "hat 1,5 s gedauert"),
        ("Kitchen does not answer: speaks HTTP, not HTTPS", "Kitchen antwortet nicht: spricht HTTP, nicht HTTPS"),
        ("Kitchen does not answer: connection refused", "Kitchen antwortet nicht: connection refused"),
        ("since; no login on Kitchen", "seit; auf Kitchen keine Anmeldung"),
        ("a reason; with a semicolon", "ein Grund; mit Strichpunkt"),
        ("since; since", "seit jeher"),
        ("since; a reason; with a semicolon; 2 alerts", "seit; ein Grund; mit Strichpunkt; 2 Alarme"),
        ("since; something nobody wrote down", "seit; something nobody wrote down"),
        ("{braces} around Kitchen", "{Klammern} um Kitchen"),
        ("1 alert", "1 Alarm"),
        ("0 alerts", "0 Alarme"),
        ("3 alerts on Kitchen", "3 Alarme bei Kitchen"),
    ],
)
def test_a_finished_text_is_said_in_the_language(english: str, german: str) -> None:
    assert GERMAN.sentence(english) == german


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "text", ["", "something nobody wrote down", "x of 6 buttons are empty", "took long s", "3 cats"]
)
def test_a_text_that_is_not_known_stays_as_it_is(text: str) -> None:
    assert GERMAN.sentence(text) == text
    assert GERMAN.recognised(text) is None


@pytest.mark.os_agnostic
def test_a_text_known_only_in_part_is_not_recognised() -> None:
    assert GERMAN.recognised("since; something nobody wrote down") is None
    assert GERMAN.recognised("since; 1 alert") == "seit; 1 Alarm"
    assert GERMAN.recognised("Kitchen does not answer: connection refused") is None


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", ["{name}", "{why}", "since", "no login on", "1 alert", "K{", "}", "\\1", "Küche 🎵"])
def test_a_speakers_name_is_never_read_as_a_text(name: str) -> None:
    assert GERMAN.sentence(f"{name} does not answer") == f"{name} antwortet nicht"
    assert GERMAN.say("{name} does not answer", name=name) == f"{name} antwortet nicht"


@pytest.mark.os_agnostic
def test_the_trailing_name_does_not_swallow_the_next_sentence() -> None:
    assert (
        GERMAN.sentence("no login on Kitchen; no login on Bath")
        == "auf Kitchen keine Anmeldung; auf Bath keine Anmeldung"
    )


@pytest.mark.os_agnostic
def test_a_name_with_a_semicolon_keeps_its_sentence() -> None:
    assert GERMAN.sentence("no login on Kitchen; upstairs") == "auf Kitchen; upstairs keine Anmeldung"


@pytest.mark.os_agnostic
def test_a_list_is_said_part_by_part_and_a_signed_number_keeps_its_sign() -> None:
    texts = {
        "held by {holders:l}": "belegt auf: {holders}",
        "{name} button {slot:n}": "{name}, Taste {slot}",
        "off by {hours:d} h": "um {hours} h falsch",
    }
    words = Words(language=Language.DE, texts=texts, nouns={}, decimal=",")
    assert words.recognised("held by Kitchen button 2, Hall button 3") == "belegt auf: Kitchen, Taste 2, Hall, Taste 3"
    assert words.sentence("held by Kitchen button 2, nobody") == "belegt auf: Kitchen, Taste 2, nobody"
    assert words.recognised("held by Kitchen button 2, nobody") is None
    assert words.sentence("off by +2.5 h") == "um +2,5 h falsch"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("took 3 s", "dauerte 3"),
        ("took 3.5 s", "dauerte 3,5"),
        ("took 3 s longer than ever", None),
        ("offset 3", "Abweichung 3"),
        ("offset 3 at first", None),
        ("offset 192.0.2.1", None),
        ("Kitchen waited 3", "Kitchen wartete 3"),
        ("Kitchen waited 3 times", None),
        ("no answer from 192.0.2.1", "keine Antwort von 192.0.2.1"),
    ],
)
def test_a_number_ends_where_it_ends_and_an_address_is_no_number(text: str, said: str | None) -> None:
    texts = {
        "took {seconds:d} s": "dauerte {seconds}",
        "offset {hours:d}": "Abweichung {hours}",
        "{name} waited {seconds:d}": "{name} wartete {seconds}",
        "no answer from {where}": "keine Antwort von {where}",
    }
    assert _german(**texts).recognised(text) == said


def test_a_template_the_caller_knows_takes_its_values() -> None:
    # The caller's values are said already: one that looks English is a name.
    assert GERMAN.say("{name} does not answer: {why}", name="Bath", why="since") == "Bath antwortet nicht: since"
    assert GERMAN.say("{count:n} of {all:n} buttons are empty", count=1, all=6) == "von 6 Tasten sind 1 leer"
    assert GERMAN.say("took {seconds:d} s", seconds=2.5) == "hat 2,5 s gedauert"


@pytest.mark.os_agnostic
def test_a_template_without_a_translation_is_said_in_english() -> None:
    assert GERMAN.say("not written down: {name}", name="Bath") == "not written down: Bath"


@pytest.mark.os_agnostic
def test_english_says_everything_as_it_was_written() -> None:
    assert ENGLISH.sentence("Kitchen does not answer") == "Kitchen does not answer"
    assert ENGLISH.say("{name} does not answer: {why:s}", name="Bath", why="1.5 s") == "Bath does not answer: 1.5 s"
    assert ENGLISH.say("took {seconds:d} s", seconds=2.5) == "took 2.5 s"
    assert [ENGLISH.count(n, "alert") for n in (0, 1, 2)] == ["0 alerts", "1 alert", "2 alerts"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("words", "said"),
    [
        (GERMAN, {0: "Alarme", 1: "Alarm", 2: "Alarme", 21: "Alarme"}),
        (FRENCH, {0: "alerte", 1: "alerte", 2: "alertes"}),
        (
            RUSSIAN,
            {
                0: "A5",
                1: "A1",
                2: "A2",
                3: "A2",
                4: "A2",
                5: "A5",
                11: "A5",
                12: "A5",
                14: "A5",
                21: "A1",
                22: "A2",
                111: "A5",
            },
        ),
    ],
)
def test_each_language_counts_by_its_own_rule(words: Words, said: dict[int, str]) -> None:
    assert {n: words.count(n, "alert") for n in said} == {n: f"{n} {form}" for n, form in said.items()}


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("texts", "why"),
    [
        ({"{name} is off": "ist aus"}, "placeholders"),
        ({"{name} is off": "{nme} ist aus"}, "placeholders"),
        ({"is off": "{name} ist aus"}, "placeholders"),
        ({"{a}{b} is off": "{a}{b} ist aus"}, "side by side"),
        ({"{a}": "{a}"}, "no words"),
        ({"{a:x} is off": "{a} ist aus"}, "kind"),
        ({"{a} and {a}": "{a} und {a}"}, "twice"),
        ({"{a is off": "{a} ist aus"}, "braces"),
        ({"is off": ""}, "empty"),
        ({"{x:n} h": "{x} Std.", "{x:d} h": "{x} h"}, r"'\{x:d\} h': another entry differs from it in its kinds only"),
    ],
)
def test_a_damaged_entry_is_refused(texts: dict[str, str], why: str) -> None:
    with pytest.raises(CatalogueError, match=why):
        Words(language=Language.DE, texts=texts, nouns={}, decimal=",")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("forms", "why"),
    [
        ({"one": "a", "few": "b"}, "'alert': no form for many"),
        ({"one": "a", "few": "b", "many": "c", "other": "d"}, "'alert': no language form is called other"),
        ({"one": "a", "few": " ", "many": ""}, "'alert': nothing stands for few, many"),
    ],
)
def test_a_noun_whose_forms_are_not_those_of_its_language_is_refused(forms: dict[str, str], why: str) -> None:
    with pytest.raises(CatalogueError, match=re.escape(why)):
        Words(language=Language.RU, texts={}, nouns={"alert": forms}, decimal=",")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("sign", ["", "7", ", ", "..", chr(0x66B)])
def test_a_decimal_sign_that_is_neither_a_point_nor_a_comma_is_refused(sign: str) -> None:
    with pytest.raises(CatalogueError, match="decimal sign"):
        Words(language=Language.DE, texts={}, nouns={}, decimal=sign)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "unit", ["a", "; ", " on ", "since; ", ", ", "(", "(, ", " does not answer: ", "a does not answer: "]
)
def test_the_time_grows_with_the_length_of_the_text_only(unit: str) -> None:
    def spent(size: int) -> float:
        text = (unit * size)[:size]
        times: list[float] = []
        for _ in range(5):
            # CPU time of this thread: on a busy machine the wall clock counts the pauses too.
            started = time.thread_time()
            GERMAN.sentence(text)
            times.append(time.thread_time() - started)
        return min(times)

    # 16 times the text: linear stays far below, quadratic would be 256 times.
    assert spent(320_000) < 80 * spent(20_000)


def _german(**texts: str) -> Words:
    return Words(language=Language.DE, texts=texts, nouns={}, decimal=",")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("day", "known"),
    [
        ("2026-12-04", True),
        ("2026-12-04 16:50", True),
        ("2026-12-04 16:50 CEST", True),
        ("2026-12-04 16:50:01 UTC", True),
        ("2026-12-04 16:50 ChST", True),
        ("Friday", False),
        ("2026-12-4", False),
    ],
)
def test_a_time_shows_where_it_ends(day: str, known: bool) -> None:
    words = _german(**{"at {when:t} {what} was sent": "um {when} wurde {what} gesendet"})
    said = f"um {day} wurde no key gesendet"
    assert words.recognised(f"at {day} no key was sent") == (said if known else None)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("figures", "said"),
    [("2 min not on Wi-Fi", "2 min nicht im WLAN"), ("on 2026-12-03", "on 2026-12-03")],
)
def test_a_last_value_that_shows_its_end_is_read_from_the_end(figures: str, said: str) -> None:
    words = _german(
        **{"{figures:s} on {day:t}": "{figures} am {day}", "{n:n} min not on Wi-Fi": "{n} min nicht im WLAN"}
    )
    assert words.sentence(f"{figures} on 2026-12-04") == f"{said} am 2026-12-04"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("Bath (off, on), Hall", "Bath (aus, an), Hall"),
        ("off (off; on)", "aus (aus; an)"),
        ("off, on", "aus, an"),
        ("(off, on", "(off, an"),
        ("Bath (off, on), Hall (off, on", "Bath (aus, an), Hall (off, an"),
    ],
)
def test_what_stands_in_brackets_is_no_part_of_a_list(text: str, said: str) -> None:
    texts = {"off": "aus", "on": "an", "{name} ({what:l})": "{name} ({what})", "off ({what:s})": "aus ({what})"}
    assert _german(**{**texts, "Rooms: {rooms:l}": "Räume: {rooms}"}).sentence(f"Rooms: {text}") == f"Räume: {said}"


@pytest.mark.os_agnostic
def test_another_program_s_words_are_no_gap() -> None:
    words = _german(**{"failed: {why:f}": "gescheitert: {why}", "refused": "abgelehnt"})
    assert words.recognised("failed: refused") == "gescheitert: abgelehnt"
    assert words.recognised("failed: 552 rejected") == "gescheitert: 552 rejected"


@pytest.mark.os_agnostic
def test_a_known_whole_wins_over_a_part_that_is_unknown() -> None:
    words = _german(
        **{"held: {what:f}. Reset it.": "gesperrt: {what}. Freigeben.", "held: {what:s}": "gesperrt: {what}"}
    )
    assert words.sentence("held: a; b. Reset it.") == "gesperrt: a; b. Freigeben."


@pytest.mark.os_agnostic
def test_the_known_parts_of_a_text_cut_at_its_end_are_said() -> None:
    words = _german(**{"{n:n} off": "{n} aus", "{name}: {what:s}": "{name}: {what}", "on": "an"})
    assert words.sentence("3 off; 2 off; Bath: on; Hal...") == "3 aus; 2 aus; Bath: an; Hal..."


@pytest.mark.os_agnostic
def test_a_sentence_with_a_semicolon_of_its_own_is_said_as_one_where_no_part_is_known() -> None:
    words = _german(**{"{what:s} broke; the rest stays": "{what} ist kaputt; der Rest bleibt"})
    assert words.sentence("Hall broke; the rest stays") == "Hall ist kaputt; der Rest bleibt"


@pytest.mark.os_agnostic
def test_a_semicolon_in_brackets_does_not_part_a_sentence() -> None:
    words = _german(**{"{name} ({why:s})": "{name} ({why})", "on": "an", "off": "aus"})
    assert words.recognised("Bath (on; off); on") == "Bath (an; aus); an"


@pytest.mark.os_agnostic
def test_a_day_in_a_text_counts_for_the_template_that_names_it() -> None:
    texts = {
        "Wi-Fi {day:t}: {told:l}": "WLAN {day}: {told}",
        "{name} lost {n:n} slow {m:n} ({why:l})": "{name} Ausfall {n} stumm {m} ({why})",
        "no login {n:n} min": "keine Anmeldung {n} min",
    }
    said = _german(**texts).sentence(
        "Wi-Fi 2026-12-04: A lost 1 slow 2 (no login 3 min), B lost 4 slow 5 (no login 6 min)"
    )
    assert said == (
        "WLAN 2026-12-04: A Ausfall 1 stumm 2 (keine Anmeldung 3 min), B Ausfall 4 stumm 5 (keine Anmeldung 6 min)"
    )


@pytest.mark.os_agnostic
def test_of_two_templates_with_as_many_words_the_one_that_opens_the_text_is_taken() -> None:
    texts = {"{name} button {slot}": "{name}, Taste {slot}", "held by {names:l}": "belegt auf: {names}"}
    assert _german(**texts).sentence("held by A button 1, B button 2") == "belegt auf: A, Taste 1, B, Taste 2"


def test_a_named_template_is_found_whatever_kinds_the_caller_leaves_out() -> None:
    assert GERMAN.say("{name} does not answer: {why}", name="Bath", why="seit") == "Bath antwortet nicht: seit"


def test_a_text_of_the_program_s_own_that_is_not_known_is_counted() -> None:
    words = _german(**{"it is off": "es ist aus"}).for_one_message()

    assert (words.own_text("it is off"), words.unsaid) == ("es ist aus", frozenset())
    assert words.own_text("look at the plug") == "look at the plug"
    assert words.unsaid == {"look at the plug"}
