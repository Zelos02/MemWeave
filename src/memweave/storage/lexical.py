"""Shared write/query tokenization for the SQLite FTS5 mirror."""

import re
import unicodedata
from hashlib import sha256
from itertools import islice

_HAN = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af"
_TERMS = re.compile(
    rf"(?P<han>[{_HAN}]+)|(?P<identifier>(?:(?![{_HAN}])[^\W_])+(?:[@_+./#-]+(?:(?![{_HAN}])[^\W_])+)*(?:[+#]+)?)"
)
_BOUNDARY = "zzhanboundaryzz"
_MATCH_LIMIT = 128
_ENGLISH = re.compile(r"[A-Za-z]{3,64}")
_STOP = frozenset(
    "all also and any are about been can could did does for from have had has how into its many much "
    "may might our please she should some tell than that the their them then there they this those "
    "was were what when where which who why will with would you your".split()
)


def english_words(text: str) -> list[str]:
    """Only feed stand-alone English words to the auxiliary stemmer."""
    words = []
    normalized = unicodedata.normalize("NFKC", text)
    for match in _TERMS.finditer(normalized):
        word = match.group()
        if not _ENGLISH.fullmatch(word) or not (word.islower() or word.istitle()):
            continue
        if normalized[max(0, match.start() - 1):match.start()] in ("/", "\\", "_", "@"):
            continue
        if normalized[match.end():match.end() + 1] in ("/", "\\", "_"):
            continue
        word = word.lower()
        if word not in _STOP:
            words.append(word)
    return words


def stem_expression(text: str) -> str | None:
    terms = list(dict.fromkeys(english_words(text)))[:_MATCH_LIMIT]
    return " OR ".join(f'"{word}"' for word in terms) or None


def merge_lexical_hits(exact, stems, limit: int):
    """Protect the exact head, then reserve up to a quarter of a full pool for alternatives."""
    slots = max(1, limit // 4)
    protected = min(len(exact), max(1, limit - slots))
    head = min(protected, 8, max(1, limit // 2))
    seen = {row["turn_id"] for row in exact[:protected]}
    merged = list(exact[:head])
    tail = iter(exact[head:protected])
    for row in stems:
        if row["turn_id"] in seen:
            continue
        if len(seen) >= limit:
            break
        seen.add(row["turn_id"])
        merged.append(row)
        merged.extend(islice(tail, 2))
    merged.extend(tail)
    merged.extend(row for row in exact[protected:] if row["turn_id"] not in seen)
    return merged[:limit]


def _terms(text: str) -> list[tuple[str, list[str]]]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    terms = []
    for match in _TERMS.finditer(normalized):
        value = match.group()
        if match.lastgroup == "han":
            bigrams = [value[index : index + 2] for index in range(len(value) - 1)]
            terms.append(("han", bigrams or [value]))
        else:
            # Hex preserves punctuation in one unicode61 token. Hash very long terms.
            encoded = value.encode("utf-8")
            token = "id" + encoded.hex() if len(encoded) <= 64 else "idh" + sha256(encoded).hexdigest()
            terms.append(("identifier", [token]))
    return terms


def coverage_terms(text: str) -> set[str]:
    """Unencoded terms for overlap tests, independent of FTS query construction."""
    words = set()
    for match in _TERMS.finditer(unicodedata.normalize("NFKC", text).casefold()):
        word = match.group()
        if match.lastgroup == "han" and len(word) > 1:
            words.update(word[i:i+2] for i in range(len(word)-1))
        elif word not in _STOP and (len(word) >= 3 or not word.isascii() or word.isdigit()):
            words.add(word)
    return words


def index_terms(text: str) -> tuple[str, str]:
    groups = _terms(text)
    han = [" ".join(tokens) for kind, tokens in groups if kind == "han"]
    identifiers = [tokens[0] for kind, tokens in groups if kind == "identifier"]
    return f" {_BOUNDARY} ".join(han), " ".join(identifiers)


def match_expression(text: str) -> str | None:
    groups = _terms(text)
    expressions = []
    for kind, tokens in groups:
        if kind == "identifier":
            expressions.append(f'identifiers : "{tokens[0]}"')
        elif len(tokens) <= 5:
            expressions.append(f'lexemes : "{" ".join(tokens)}"')
        else:
            # Natural-language queries can match a term inside a long Han phrase.
            expressions.extend(f'lexemes : "{token}"' for token in tokens)
    return " OR ".join(list(dict.fromkeys(expressions))[:_MATCH_LIMIT]) or None
