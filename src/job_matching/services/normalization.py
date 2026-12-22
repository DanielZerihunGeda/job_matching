"""Versioned deterministic normalization and Levenshtein resolution policy."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple
from urllib.parse import urlsplit, urlunsplit

from job_matching.core.config import normalizer_version

NORMALIZER_VERSION = normalizer_version()
FUZZY_THRESHOLD = 0.85


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", value)
    normalized = normalized.casefold()
    normalized = re.sub(r"[^\w\s-]", " ", normalized, flags=re.UNICODE)
    return re.sub(r"[\s_-]+", " ", normalized).strip()


def normalize_iso(value: str | None) -> str | None:
    return value.strip().upper() if value and value.strip() else None


def normalize_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlsplit(value.strip())
    host = (parsed.hostname or "").casefold()
    port = f":{parsed.port}" if parsed.port else ""
    return urlunsplit(
        (
            parsed.scheme.casefold(),
            host + port,
            parsed.path.rstrip("/"),
            parsed.query,
            "",
        )
    )


def composite(*values: str | None) -> str:
    return "|".join(normalize_text(value) for value in values)


def levenshtein_similarity(left: str, right: str) -> float:
    if left == right:
        return 1.0
    if not left or not right:
        return 0.0
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for row, left_char in enumerate(left, 1):
        current = [row]
        for column, right_char in enumerate(right, 1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[column] + 1,
                    previous[column - 1] + (left_char != right_char),
                )
            )
        previous = current
    return 1.0 - previous[-1] / max(len(left), len(right))


@dataclass(frozen=True, slots=True)
class ResolutionCandidate:
    entity_id: str
    normalized_value: str


class EntityComparison(NamedTuple):
    score: float
    value: str
    entity_id: str


@dataclass(frozen=True, slots=True)
class ResolutionDecision:
    entity_id: str | None
    method: str
    score: float
    comparisons: tuple[EntityComparison, ...] = ()


def choose_fuzzy(
    value: str,
    candidates: Iterable[ResolutionCandidate],
    threshold: float = FUZZY_THRESHOLD,
) -> ResolutionDecision:
    scored = sorted(
        (
            EntityComparison(
                levenshtein_similarity(value, item.normalized_value),
                item.normalized_value,
                item.entity_id,
            )
            for item in candidates
        ),
        key=lambda item: (-item.score, item.entity_id),
    )
    if not scored or scored[0].score < threshold:
        return ResolutionDecision(
            None,
            "created_below_threshold",
            scored[0].score if scored else 0.0,
            tuple(scored),
        )
    best = scored[0]
    return ResolutionDecision(best.entity_id, "fuzzy_reused", best.score, tuple(scored))


_LEVELS = {"intern", "junior", "mid", "senior", "lead", "staff", "principal"}
_EXPANSIONS = {
    "sr": "senior",
    "snr": "senior",
    "jr": "junior",
    "mgr": "manager",
    "eng": "engineer",
}
_ROMAN = {"i": "junior", "ii": "mid", "iii": "senior"}
_SUFFIX = re.compile(r"\s+(?:plc|p l c|ltd|inc|llc|gmbh|sc|s c|share company)$")


def role_title_key(title: str) -> tuple[str, str | None]:
    words = [
        _EXPANSIONS.get(word, word)
        for word in normalize_text(title).replace("mid level", "mid").split()
    ]
    level = None
    if words and words[-1] in _ROMAN:
        level = _ROMAN[words.pop()]
    kept = []
    for word in words:
        if word in _LEVELS:
            level = word
        else:
            kept.append(word)
    return " ".join(kept) or normalize_text(title), level


def organization_key(name: str) -> tuple[str, list[str]]:
    aliases = [
        alias.strip() for alias in re.findall(r"\(([^()]+)\)", name) if alias.strip()
    ]
    normalized = normalize_text(re.sub(r"\([^()]+\)", " ", name)) or normalize_text(
        name
    )
    return _SUFFIX.sub("", normalized), aliases


def accept_alias(
    canonical: str, alias: str, threshold: float = FUZZY_THRESHOLD
) -> bool:
    key = normalize_text(alias)
    return (
        bool(key) and levenshtein_similarity(normalize_text(canonical), key) < threshold
    )


def best_match(
    value: str,
    candidates: Iterable[tuple[str, str, Iterable[str]]],
    threshold: float = FUZZY_THRESHOLD,
    *,
    comparisons: list[dict] | None = None,
) -> tuple[str | None, float]:
    key = normalize_text(value)
    best = None
    score = 0.0
    for node_id, name, aliases in candidates:
        similarity, matched = max(
            (
                (levenshtein_similarity(key, normalize_text(text)), text)
                for text in (name, *aliases)
            ),
            key=lambda pair: pair[0],
        )
        if comparisons is not None:
            comparisons.append({"id": node_id, "matched": matched, "score": similarity})
        if similarity > score or (
            similarity == score and (best is None or node_id < best)
        ):
            best, score = node_id, similarity
    return (best if score >= threshold else None), score
