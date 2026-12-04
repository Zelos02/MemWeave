"""Select a Chinese or English prompt from the user's prose."""

import re
from collections.abc import Iterable
from typing import Literal

PromptLanguage = Literal["zh", "en"]

_QUOTED_OR_CODE = re.compile(
    r"```[\s\S]*?```|`[^`\r\n]+`|\"[^\"\r\n]+\"|“[^”]+”|‘[^’]+’|「[^」]+」|『[^』]+』"
    r"|(?<!\w)'[^'\r\n]+'(?!\w)"
)
_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f]")
_LATIN = re.compile(r"[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f]")


def prose_language(text: str, *, proper_nouns: Iterable[str] = ()) -> PromptLanguage | None:
    """Classify the dominant script, ignoring quotes, code and supplied proper names."""
    prose = _QUOTED_OR_CODE.sub(" ", text)
    names = sorted({name.strip() for name in proper_nouns if name.strip()}, key=len, reverse=True)
    if names:
        exact_names = "|".join(re.escape(name) for name in names)
        prose = re.sub(rf"(?<!\w)(?:{exact_names})(?!\w)", " ", prose, flags=re.IGNORECASE)
    han, latin = len(_HAN.findall(prose)), len(_LATIN.findall(prose))
    if not (han or latin):
        return None
    # Compare a Han character with a short Latin word, not with a single letter.
    return "zh" if 4 * han >= latin else "en"


def question_language(text: str) -> PromptLanguage:
    """Select a template even for a question with no classifiable prose."""
    return prose_language(text) or ("zh" if _HAN.search(text) else "en")
