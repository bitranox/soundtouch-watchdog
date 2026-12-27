"""The languages a message can be sent in: one file of texts each, shipped with the package.

English has no file: the texts in the code are English. A shipped file is checked whole when it is
first read, and the tests read every one, so a damaged file never reaches a release.
"""

from __future__ import annotations

import logging
import tomllib
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ValidationError

from soundtouch_watchdog.domain.spoken import ENGLISH, CatalogueError, Language, Words
from soundtouch_watchdog.domain.text import exception_text

__all__ = ["read_words", "words_of", "words_or_english"]

logger = logging.getLogger(__name__)


class _Catalogue(BaseModel, frozen=True, extra="forbid", strict=True):
    decimal: str
    nouns: dict[str, dict[str, str]]
    texts: dict[str, str]


@lru_cache(maxsize=len(Language))
def words_of(language: Language) -> Words:
    """What a message in ``language`` is said with.

    Args:
        language: The language.

    Returns:
        Its texts, read from the package once.

    Raises:
        CatalogueError: The shipped file is damaged.
        OSError: The shipped file is missing or cannot be read.

    Examples:
        >>> words_of(Language.DE).sentence("since")
        'seit'
    """
    if language is Language.EN:
        return ENGLISH
    return read_words(language, Path(__file__).parent / f"{language.value}.toml")


def words_or_english(language: Language) -> Words:
    """As :func:`words_of`, but English when the language's file cannot be used.

    A broken file in the package must stop neither the loop nor the alerts it sends.

    Args:
        language: The language.

    Returns:
        Its texts, or English after one logged error.
    """
    try:
        return words_of(language)
    except (CatalogueError, OSError) as exc:
        logger.error(
            "the texts of the language %s cannot be used (%s); every message is sent in English",
            language.value,
            type(exc).__name__,
            extra={"language": language.value},
        )
        return ENGLISH


def read_words(language: Language, path: Path) -> Words:
    """A language's texts from one file.

    Args:
        language: The language the file is in.
        path: The file.

    Returns:
        The texts.

    Raises:
        CatalogueError: The file is damaged; the message names it and what is wrong.
        OSError: The file cannot be read.
    """
    try:
        read = _Catalogue.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))
        return Words(language=language, texts=read.texts, nouns=read.nouns, decimal=read.decimal)
    except ValidationError as exc:
        wrong = "; ".join(f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors())
        raise CatalogueError(f"{path.name}: {wrong}") from exc
    except ValueError as exc:  # tomllib's TOMLDecodeError, a text that is not UTF-8, a damaged entry
        raise CatalogueError(f"{path.name}: {exception_text(exc)}") from exc
