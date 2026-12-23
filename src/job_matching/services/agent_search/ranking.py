"""Validate graph evidence and score every accepted criterion in application code."""

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from job_matching.schemas.matching import (
    CandidateMatch,
    CandidateMatchRequest,
    Criterion,
    SignalScore,
)


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    criterion_id: str = Field(alias="criterionId")
    matched: str | None
    score: float = Field(ge=0, le=1.000001)


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    candidate_id: str = Field(alias="candidateId", pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    evidence: list[Evidence]


_ROWS = TypeAdapter(list[Row])


def check_rows(data: object, criteria: Sequence[Criterion]) -> list[Row]:
    try:
        rows = _ROWS.validate_python(data)
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        raise ValueError(
            f"Expected candidateId and evidence [criterionId, matched, score 0..1]. {error['loc']}: {error['msg']}"
        ) from None
    if len(rows) > 200 or len({r.candidate_id for r in rows}) != len(rows):
        raise ValueError("Return at most 200 unique Candidates")
    ids = {c.id for c in criteria}
    for row in rows:
        if (
            len(row.evidence) != len(ids)
            or {e.criterion_id for e in row.evidence} != ids
        ):
            raise ValueError(
                "Return exactly one evidence entry for each of "
                + ", ".join(sorted(ids))
            )
        for evidence in row.evidence:
            evidence.score = (
                min(1.0, evidence.score) if evidence.matched is not None else 0.0
            )
    return rows


@dataclass
class Ranking:
    matches: list[CandidateMatch]
    unmet: list[Criterion]
    considered: list[CandidateMatch]
    has_score: bool


def rank(
    rows: list[Row], criteria: Sequence[Criterion], request: CandidateMatchRequest
) -> Ranking:
    total = sum(c.weight for c in criteria)
    met = set()
    considered = []
    matches = []
    has_score = False
    for row in rows:
        evidence = {e.criterion_id: e for e in row.evidence}
        weighted = covered = 0.0
        eligible = True
        signals = []
        for c in criteria:
            entry = evidence[c.id]
            score = entry.score if entry.score >= (c.threshold or 0) else 0.0
            if score > 0:
                has_score = True
                if c.kind != "experience_years" or score == 1:
                    met.add(c.id)
            elif c.kind in ("city", "country") and c.strength == "mandatory":
                eligible = False
            weighted += score * c.weight
            if entry.matched is not None:
                covered += c.weight
            signals.append(
                SignalScore(
                    signal_id=c.id,
                    category="semantic" if c.kind == "work" else "structured",
                    score=score,
                    evidence_present=entry.matched is not None,
                    match_method={
                        "work": "cosine",
                        "experience_years": "range_ratio",
                    }.get(c.kind, "name_similarity"),
                )
            )
        final = weighted / total if total else 0.0
        match = CandidateMatch(
            candidate_id=row.candidate_id,
            final_score=final,
            evidence_coverage=covered / total if total else 0.0,
            structured_signals=[s for s in signals if s.category == "structured"],
            semantic_signals=[s for s in signals if s.category == "semantic"],
            match_summary=[
                f"{s.signal_id}:{s.match_method}" for s in signals if s.score > 0
            ][:20],
        )
        considered.append(match)
        if eligible and final > 0 and final >= request.score_threshold:
            matches.append(match)
    matches.sort(key=lambda m: (-m.final_score, -m.evidence_coverage, m.candidate_id))
    unmet = [c for c in criteria if c.strength == "mandatory" and c.id not in met]
    return Ranking(matches[: request.result_limit], unmet, considered, has_score)


def merge_rows(
    groups: Sequence[dict[str, Row]], criteria: Sequence[Criterion]
) -> list[Row]:
    """Missing evidence in any batch counts as zero, with its original weight."""
    merged: dict[str, dict[str, Evidence]] = {}
    for group in groups:
        for candidate, row in group.items():
            merged.setdefault(candidate, {}).update(
                (entry.criterion_id, entry) for entry in row.evidence
            )
    return [
        Row(
            candidateId=candidate,
            evidence=[
                entries.get(c.id) or Evidence(criterionId=c.id, matched=None, score=0)
                for c in criteria
            ],
        )
        for candidate, entries in merged.items()
    ]
