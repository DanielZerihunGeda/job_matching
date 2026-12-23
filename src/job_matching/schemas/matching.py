"""Strict public and internal contracts for deterministic candidate matching."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

RequirementStrength = Literal["mandatory", "preferred"]
TextRequirementType = Literal[
    "skill",
    "certification",
    "certification_issuer",
    "language",
    "country",
    "city",
    "role_title",
    "industry",
    "employment_type",
    "proficiency",
]


def _camel(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part.title() for part in tail)


class MatchModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        alias_generator=_camel,
        populate_by_name=True,
    )


class RequirementFields(MatchModel):
    source_text: str = Field(min_length=1, max_length=1_000)
    strength: RequirementStrength
    requested_weight: float | None = Field(default=None, gt=0, le=10)


class TextRequirement(RequirementFields):
    requirement_type: TextRequirementType
    canonical_name: str | None = Field(default=None, min_length=1, max_length=256)
    observed_value: str = Field(
        min_length=1,
        max_length=256,
        validation_alias=AliasChoices("observedValue", "rawValue", "observed_value", "raw_value"),
        serialization_alias="observedValue",
    )

    @property
    def raw_value(self) -> str:
        """Compatibility accessor while callers migrate to observedValue."""

        return self.observed_value


class LocationValue(MatchModel):
    city: str | None = Field(default=None, min_length=1, max_length=256)
    country: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def require_component(self) -> Self:
        if not any((self.city, self.country)):
            raise ValueError("location requires at least one component")
        return self


class LocationRequirement(RequirementFields):
    requirement_type: Literal["location"]
    raw_value: LocationValue


class ExperienceValue(MatchModel):
    minimum_years: float = Field(ge=0, le=80)
    maximum_years: float | None = Field(default=None, ge=0, le=80)

    @model_validator(mode="after")
    def validate_range(self) -> Self:
        if self.maximum_years is not None and self.maximum_years < self.minimum_years:
            raise ValueError("maximum experience precedes minimum")
        return self


class ExperienceRequirement(RequirementFields):
    requirement_type: Literal["experience"]
    raw_value: ExperienceValue


RawRequirement = Annotated[
    TextRequirement | LocationRequirement | ExperienceRequirement,
    Field(discriminator="requirement_type"),
]


class SemanticRequirement(RequirementFields):
    requirement_type: Literal["project_meaning"]
    query: str = Field(min_length=1, max_length=2_000)


class UnsupportedRequirement(RequirementFields):
    requirement_type: Literal["unsupported", "ambiguous"]
    raw_value: str = Field(min_length=1, max_length=512)
    reason: str = Field(min_length=1, max_length=256)


class RawSearchIntent(MatchModel):
    schema_version: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    requirements: list[RawRequirement] = Field(default_factory=list, max_length=100)
    semantic_requirements: list[SemanticRequirement] = Field(
        default_factory=list, max_length=20
    )
    unsupported_requirements: list[UnsupportedRequirement] = Field(
        default_factory=list, max_length=20
    )


class CanonicalComponents(MatchModel):
    city_key: str | None = Field(default=None, max_length=160)
    country_key: str | None = Field(default=None, max_length=160)
    minimum_years: float | None = Field(default=None, ge=0, le=80)
    maximum_years: float | None = Field(default=None, ge=0, le=80)


class ResolvedRequirement(MatchModel):
    original: RawRequirement
    canonical_key: str | None = Field(default=None, max_length=160)
    canonical_value: str | None = Field(default=None, max_length=256)
    canonical_components: CanonicalComponents | None = None
    resolution_status: Literal["resolved", "ambiguous", "unresolved"]
    resolution_method: Literal[
        "stable_id",
        "authoritative_code",
        "canonical",
        "alias",
        "levenshtein",
        "semantic",
        "structured",
        "ambiguous",
        "unresolved",
    ]
    resolution_confidence: float = Field(ge=0, le=1)
    alias_catalog_version: str = Field(max_length=64)
    normalizer_version: str = Field(max_length=64)
    source_text: str = Field(min_length=1, max_length=1_000)
    strength: RequirementStrength


class ResolvedSearchIntent(MatchModel):
    schema_version: str = Field(max_length=64)
    requirements: list[ResolvedRequirement] = Field(max_length=100)
    semantic_requirements: list[SemanticRequirement] = Field(max_length=20)
    unsupported_requirements: list[UnsupportedRequirement] = Field(max_length=20)
    unresolved_mandatory_requirements: list[ResolvedRequirement | UnsupportedRequirement] = Field(
        max_length=100
    )
    alias_catalog_version: str = Field(max_length=64)
    normalizer_version: str = Field(max_length=64)


class PlanSignal(MatchModel):
    signal_id: str = Field(min_length=1, max_length=128)
    requirement_type: str = Field(min_length=1, max_length=64)
    canonical_key: str | None = Field(default=None, max_length=160)
    canonical_value: str | None = Field(default=None, max_length=256)
    canonical_components: CanonicalComponents | None = None
    strength: RequirementStrength
    weight: float = Field(gt=0, le=10)
    source_text: str = Field(min_length=1, max_length=1_000)


class SemanticQuery(MatchModel):
    signal_id: str = Field(min_length=1, max_length=128)
    query: str = Field(min_length=1, max_length=2_000)
    strength: RequirementStrength
    weight: float = Field(gt=0, le=10)
    source_text: str = Field(min_length=1, max_length=1_000)


class SearchPlan(MatchModel):
    plan_version: str = Field(max_length=64)
    intent_schema_version: str = Field(max_length=64)
    alias_catalog_version: str = Field(max_length=64)
    normalizer_version: str = Field(max_length=64)
    complete: bool
    hard_constraints: list[PlanSignal] = Field(max_length=100)
    structured_signals: list[PlanSignal] = Field(max_length=100)
    semantic_queries: list[SemanticQuery] = Field(max_length=20)
    unresolved_mandatory_requirements: list[ResolvedRequirement | UnsupportedRequirement] = Field(
        max_length=100
    )


class CandidateMatchRequest(MatchModel):
    job_description: str = Field(min_length=1, max_length=100_000)
    score_threshold: float = Field(default=0, ge=0, le=1)
    result_limit: int = Field(default=20, ge=1, le=100)


class SignalScore(MatchModel):
    signal_id: str = Field(max_length=128)
    category: Literal["structured", "semantic"]
    score: float = Field(ge=0, le=1)
    evidence_present: bool
    match_method: str = Field(max_length=64)


class CandidateMatch(MatchModel):
    candidate_id: str = Field(min_length=1, max_length=128)
    final_score: float = Field(ge=0, le=1)
    evidence_coverage: float = Field(ge=0, le=1)
    structured_signals: list[SignalScore] = Field(max_length=100)
    semantic_signals: list[SignalScore] = Field(max_length=20)
    match_summary: list[str] = Field(max_length=20)


CriterionKind = Literal[
    "skill", "role_title", "language", "certification", "certification_issuer",
    "industry", "employment_type", "city", "country", "experience_years", "work",
]


class Criterion(MatchModel):
    searched: bool = True
    id: str
    kind: CriterionKind
    observed: str
    strength: RequirementStrength
    threshold: float | None
    weight: float


class CandidateMatchResponse(MatchModel):
    outcome: Literal["matched", "no_matches", "no_criteria"] | None = None
    criteria: list[Criterion] = Field(default_factory=list)
    intent_schema_version: str = Field(max_length=64)
    search_plan_version: str = Field(max_length=64)
    alias_catalog_version: str = Field(max_length=64)
    normalizer_version: str = Field(max_length=64)
    plan_complete: bool
    provisional: bool
    unresolved_mandatory_requirements: list[ResolvedRequirement | UnsupportedRequirement] = Field(
        max_length=100
    )
    matches: list[CandidateMatch] = Field(max_length=100)


__all__ = [
    "CandidateMatch",
    "CandidateMatchRequest",
    "CandidateMatchResponse",
    "CanonicalComponents",
    "ExperienceRequirement",
    "LocationRequirement",
    "PlanSignal",
    "RawSearchIntent",
    "ResolvedRequirement",
    "ResolvedSearchIntent",
    "SearchPlan",
    "SemanticQuery",
    "SignalScore",
    "TextRequirement",
]
