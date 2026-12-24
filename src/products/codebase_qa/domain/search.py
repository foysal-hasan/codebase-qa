"""Hybrid search: symbol names, words (BM25) and meaning, joined with reciprocal rank fusion."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass

import regex

from .projects import Piece

LIMIT = 8
POOL = 32
WEIGHTS = {"symbol": 2.0, "keyword": 1.0, "semantic": 2.0}
NAME_WEIGHT, ABOUT_WEIGHT, BODY_WEIGHT = 4.0, 2.5, 1.0
K1, B = 1.2, 0.75
STOP = set(
    """a an and are as at be been by can could do does did for from get has have how i if in into is it its me my of on
or our should show that the their them there these this to us was we what when where which who why will with
would you your happen happens work works code function file find""".split()
)
TEST_PATH = re.compile(r"(?:^|/)tests?/|(?:^|/)test_|[._](?:test|spec)\.")
NAME = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")


@dataclass(frozen=True)
class Weighed:
    """The words of a piece, as they are stored for searching."""

    weights: Mapping[str, float]
    length: int


@dataclass(frozen=True)
class WordMatch[Key: Hashable]:
    key: Key
    length: int
    found: Mapping[str, float]


@dataclass(frozen=True)
class Ranked[Key: Hashable]:
    key: Key
    score: float
    found_by: Sequence[str]


def split_words(text: str) -> list[str]:
    """Identifiers by part: parseHTTPUrl and parse_url both contain `parse` and `url`."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    return regex.sub(r"[^\w]+|_", " ", spaced).lower().split()


def stem(word: str) -> str:
    for suffix, keep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not word.endswith("ss"):
            word = word[: -len(suffix)] + keep
            break
    if len(word) > 3 and word[-1] == word[-2] and word[-1] in "bdgmnprt":  # stopped, running
        return word[:-1]
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def weigh(path: str, piece: Piece) -> Weighed:
    weights: dict[str, float] = {}
    length = 0
    for text, weight in (
        (f"{piece.name} {path}", NAME_WEIGHT), (f"{piece.signature} {piece.doc}", ABOUT_WEIGHT),
        (piece.text, BODY_WEIGHT),
    ):
        words = [w for w in split_words(text) if len(w) <= 60]
        length += len(words)
        for word in words:
            weights[stem(word)] = weights.get(stem(word), 0) + weight
    return Weighed(weights, length)


def question_words(question: str) -> list[str]:
    words = [w for w in split_words(question) if 1 < len(w) <= 60 and w not in STOP]
    return list(dict.fromkeys(map(stem, words)))[:24]


def named_symbols(question: str) -> list[str]:
    """Names written like code, such as `charge_card` or `Cart.total`."""
    return sorted({
        n for n in NAME.findall(question)
        if "_" in n or "." in n or re.search(r"[a-z][A-Z]", n) or f"`{n}`" in question or f"{n}(" in question
    })


def rank_words[Key: Hashable](
    matches: Sequence[WordMatch[Key]], pieces: int, average_length: float
) -> list[Key]:
    """BM25 from the matching pieces alone: they hold every count the formula needs."""
    frequency = Counter(word for m in matches for word in m.found)
    rarity = {w: max(math.log((pieces - n + 0.5) / (n + 0.5)), 1e-6) for w, n in frequency.items()}

    def score(m: WordMatch[Key]) -> float:
        norm = K1 * (1 - B + B * m.length / (average_length or 1))
        return sum(rarity[w] * n * (K1 + 1) / (n + norm) for w, n in m.found.items())

    return [m.key for m in sorted(matches, key=score, reverse=True)[:POOL]]


def fuse[Key: Hashable](
    question: str, rankings: Mapping[str, Sequence[Key]], paths: Mapping[Key, str]
) -> list[Ranked[Key]]:
    """Ranks are joined, not scores, because the scores of the three searches cannot be compared."""
    scores: dict[Key, float] = {}
    found: dict[Key, list[str]] = {}
    for method, keys in rankings.items():
        for rank, key in enumerate(k for k in keys if k in paths):
            scores[key] = scores.get(key, 0) + WEIGHTS[method] / (60 + rank)
            found.setdefault(key, []).append(method)
    if not re.search(r"\btest", question, re.I):
        for key in scores:
            if TEST_PATH.search(paths[key]):
                scores[key] *= 0.6  # Tests repeat the words of the code they cover.
    best: Iterable[Key] = sorted(scores, key=lambda k: -scores[k])[:LIMIT]
    return [Ranked(k, round(scores[k], 5), found[k]) for k in best]


def embedding_text(path: str, piece: Piece) -> str:
    return f"{piece.kind} {piece.name} in {path}\n{piece.signature}\n{piece.doc[:600]}\n{piece.text[:1200]}"
