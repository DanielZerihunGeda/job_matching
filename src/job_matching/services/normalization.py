"""Versioned deterministic normalization and Levenshtein resolution policy."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple
from urllib.parse import urlsplit, urlunsplit

NORMALIZER_VERSION = "candidate-normalizer-v1"
FUZZY_THRESHOLD = 0.75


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


def location_composite(
    city: str | None, region: str | None, country_code: str | None
) -> str:
    return "|".join(
        (
            normalize_text(city),
            normalize_text(region),
            normalize_iso(country_code) or "",
        )
    )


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
        key=lambda item: (-item.score, item.value, item.entity_id),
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


__all__ = [
    "FUZZY_THRESHOLD",
    "NORMALIZER_VERSION",
    "EntityComparison",
    "ResolutionCandidate",
    "ResolutionDecision",
    "choose_fuzzy",
    "composite",
    "levenshtein_similarity",
    "location_composite",
    "normalize_iso",
    "normalize_text",
    "normalize_url",
]
