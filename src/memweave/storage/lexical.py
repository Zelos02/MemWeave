"""Shared write/query tokenization for the SQLite FTS5 mirror."""

import re
import unicodedata
from hashlib import sha256

_HAN = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af"
_TERMS = re.compile(
    rf"(?P<han>[{_HAN}]+)|(?P<identifier>(?:(?![{_HAN}])[^\W_])+(?:[@_+./#-]+(?:(?![{_HAN}])[^\W_])+)*(?:[+#]+)?)"
)
_BOUNDARY = "zzhanboundaryzz"
_MATCH_LIMIT = 128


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
