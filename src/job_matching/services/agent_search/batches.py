"""One parameter set and one allowed graph path per kind of requirement."""

from dataclasses import dataclass
from typing import Any, Literal

from job_matching.core.config import Settings
from job_matching.schemas.matching import CriterionKind

from .criteria import SearchCriterion


@dataclass(frozen=True)
class Path:
    relationship: str
    label: str
    value: str
    aliases: bool = False
    field: Literal["terms", "vector", "years"] = "terms"

    @property
    def pattern(self) -> str:
        edge = "x" if self.relationship == "HAS_EXPERIENCE_IN" else ""
        node = "p" if self.label == "Project" else "n"
        pattern = f"(c)-[{edge}:{self.relationship}]->({node}:{self.label})"
        if self.value == "o.industry":
            pattern += (
                " OPTIONAL MATCH (o:Organization {organizationId: x.organizationId})"
            )
        return pattern


PATHS: dict[CriterionKind, Path] = {
    "skill": Path("HAS_SKILL", "Skill", "n.name", True),
    "language": Path("SPEAKS", "Language", "n.name", True),
    "certification": Path("CERTIFIED_IN", "Certification", "n.name", True),
    "certification_issuer": Path("CERTIFIED_IN", "Certification", "n.issuer"),
    "role_title": Path("HAS_EXPERIENCE_IN", "Role", "n.name", True),
    "employment_type": Path("HAS_EXPERIENCE_IN", "Role", "x.engagementType"),
    "industry": Path("HAS_EXPERIENCE_IN", "Role", "o.industry"),
    "city": Path("LOCATED_IN", "Location", "n.city", True),
    "country": Path("LOCATED_IN", "Location", "n.country"),
    "experience_years": Path(
        "HAS_EXPERIENCE_IN", "Role", "x.tenureYears", field="years"
    ),
    "work": Path("HAS_PROJECT", "Project", "p.embedding", field="vector"),
}


@dataclass
class Batch:
    kind: CriterionKind
    criteria: list[SearchCriterion]
    params: dict[str, Any]


def batches(
    criteria: list[SearchCriterion], vectors: list[list[float]], settings: Settings
) -> list[Batch]:
    groups: dict[CriterionKind, list[SearchCriterion]] = {}
    for c in criteria:
        groups.setdefault(c.kind, []).append(c)
    embeddings = iter(vectors)
    result = []
    for kind, group in groups.items():
        field = PATHS[kind].field
        values = []
        for c in group:
            if field == "vector":
                value = next(embeddings)
            elif field == "years":
                value = c.minimum_years
            else:
                value = c.terms
            values.append({"id": c.id, field: value})
        result.append(
            Batch(
                kind,
                group,
                {
                    "criteria": values,
                    "candidateIds": None,
                    "wordScore": settings.search.word_match_score,
                    "embeddingModel": settings.embedding.model,
                },
            )
        )
    return result
