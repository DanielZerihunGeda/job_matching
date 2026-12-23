"""Verify proposed criteria against the original Job Description."""

import re
from collections.abc import Sequence

from pydantic import Field

from job_matching.core.config import SearchSettings
from job_matching.schemas.matching import (
    Criterion,
    CriterionKind,
    MatchModel,
    RequirementStrength,
)
from job_matching.services.search_intent import _DEFAULT_WEIGHTS
from job_matching.tracing.privacy import contains_contact

_SEARCH_WORDS = frozenset(
    "find me good best top great suitable candidates candidate people person profiles profile "
    "please show list search for looking we need a an the who are is with and or in "
    "some any hello hi hey there thanks".split()
)
_YEAR_WORDS = frozenset("year years yr yrs año años".split())
_UNITS: Sequence[str] = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
)
_TENS: Sequence[str] = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_NUMBER = re.compile(
    r"\b(?:(?:"
    + "|".join(_TENS)
    + r")(?:[ -](?:"
    + "|".join(_UNITS[1:10])
    + r"))?|"
    + "|".join(_UNITS)
    + r"|\d+(?:\.\d+)?)\b"
)


class ProposedCriterion(MatchModel):
    kind: CriterionKind
    observed: str
    terms: list[str] = Field(default_factory=list)
    minimum_years: float | None = None
    strength: RequirementStrength = "mandatory"


class SearchCriterion(Criterion):
    terms: list[str]
    minimum_years: float | None


def _number(value: str) -> float:
    if value[0].isdigit():
        return float(value)
    if value in _UNITS:
        return _UNITS.index(value)
    tens, *units = value.replace("-", " ").split()
    return 10 * (_TENS.index(tens) + 2) + (_UNITS.index(units[0]) if units else 0)


def _normalize(value: str) -> str:
    return " ".join(value.lower().split())


def _reason(text: str, item: ProposedCriterion, observed: str) -> str | None:
    if contains_contact(observed) or any(contains_contact(term) for term in item.terms):
        return "remove contact details"
    if not re.search(r"(?<![\w+#])" + re.escape(observed) + r"(?![\w+#])", text):
        return "quote whole words from the input"
    if not set(re.findall(r"\w+", observed)) - _SEARCH_WORDS:
        return "search words alone do not describe a requirement"
    if len(item.observed) > 512:
        return "quote at most 512 characters"
    if item.kind == "experience_years":
        if _YEAR_WORDS.isdisjoint(re.findall(r"\w+", observed)):
            return "quote a word for years. Use work for a number of projects"
        if not item.minimum_years or item.minimum_years not in map(
            _number, _NUMBER.findall(observed)
        ):
            return "minimumYears must be a positive number stated in the quote"
    elif item.minimum_years is not None:
        return "only experience_years takes minimumYears"
    if item.kind == "work" and len(item.terms) > 1:
        return "supply one capability phrase"
    return None


def accept_criteria(
    text: str, proposed: list[ProposedCriterion], settings: SearchSettings
) -> tuple[list[SearchCriterion], list[str]]:
    accepted: list[SearchCriterion] = []
    errors: list[str] = []
    seen = set()
    text = _normalize(text)
    work_count = 0
    for item in proposed:
        observed = _normalize(item.observed)
        terms = list(dict.fromkeys(_normalize(t) for t in item.terms if t.strip())) or [
            observed
        ]
        key = (item.kind, observed, tuple(terms), item.minimum_years, item.strength)
        if key in seen:
            continue
        seen.add(key)
        reason = _reason(text, item, observed)
        if len(accepted) >= 100 or (item.kind == "work" and work_count >= 20):
            reason = "response limit is 100 criteria including at most 20 work criteria"
        if reason:
            errors.append(f"{item.kind} {item.observed!r}: {reason}")
            continue
        work_count += int(item.kind == "work")
        weight_key = {"experience_years": "experience", "work": "project_meaning"}.get(
            item.kind, item.kind
        )
        accepted.append(
            SearchCriterion(
                id=f"c{len(accepted) + 1}",
                kind=item.kind,
                observed=item.observed,
                strength=item.strength,
                terms=terms,
                minimum_years=item.minimum_years,
                threshold={
                    "experience_years": None,
                    "work": settings.work_threshold,
                }.get(item.kind, settings.name_threshold),
                weight=_DEFAULT_WEIGHTS[weight_key],
            )
        )
    return accepted, errors
