"""Strict, versioned candidate profile graph contract."""

from __future__ import annotations

from datetime import date
from math import isfinite
from typing import Annotated, Self
from uuid import UUID, uuid5

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

ShortText = Annotated[str, Field(min_length=1, max_length=256)]
LocalId = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
]


class ProfileModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, populate_by_name=True
    )


class CanonicalExtraction(ProfileModel):
    canonical_name: ShortText | None = Field(default=None, alias="canonicalName")
    observed_value: ShortText | None = Field(default=None, alias="observedValue")
    extraction_confidence: float | None = Field(
        default=None, alias="extractionConfidence", ge=0, le=1
    )


class EmbeddingFields(ProfileModel):
    embedding: list[float] | None = Field(default=None, min_length=1, max_length=8192)
    embedding_model: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_embedding(self) -> Self:
        if self.embedding is not None:
            if not self.embedding_model:
                raise ValueError("embedding_model is required with embedding")
            if not all(isfinite(value) for value in self.embedding):
                raise ValueError("embedding values must be finite")
        elif self.embedding_model is not None:
            raise ValueError("embedding_model requires embedding")
        return self


class Candidate(ProfileModel):
    candidate_id: UUID
    telegram_id: int = Field(ge=-(2**63), le=2**63 - 1)
    full_name: ShortText
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=64)
    headline: str | None = Field(default=None, max_length=512)
    summary: str | None = Field(default=None, max_length=10_000)


class LLMCandidate(ProfileModel):
    full_name: ShortText
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=64)
    headline: str | None = Field(default=None, max_length=512)
    summary: str | None = Field(default=None, max_length=10_000)


class Role(EmbeddingFields, CanonicalExtraction):
    local_id: LocalId
    role_id: UUID | None = None
    title: ShortText
    description: str | None = Field(default=None, max_length=10_000)
    employment_type: str | None = Field(default=None, max_length=64)


class LLMRole(CanonicalExtraction):
    local_id: LocalId
    title: ShortText
    description: str | None = Field(default=None, max_length=10_000)
    employment_type: str | None = Field(default=None, max_length=64)


class Organization(CanonicalExtraction):
    local_id: LocalId
    organization_id: UUID | None = None
    name: ShortText
    entity_type: str | None = Field(default=None, max_length=64)
    industry: str | None = Field(default=None, max_length=256)
    industry_canonical_name: str | None = Field(default=None, max_length=256)
    industry_observed_value: str | None = Field(default=None, max_length=256)
    industry_extraction_confidence: float | None = Field(default=None, ge=0, le=1)
    website: AnyHttpUrl | None = None


class Project(EmbeddingFields):
    local_id: LocalId
    project_id: UUID | None = None
    name: ShortText
    project_type: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=10_000)
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("project end_date precedes start_date")
        return self


class LLMProject(ProfileModel):
    local_id: LocalId
    name: ShortText
    project_type: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=10_000)
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("project end_date precedes start_date")
        return self


class Skill(CanonicalExtraction):
    local_id: LocalId
    skill_id: UUID | None = None
    name: ShortText
    category: str | None = Field(default=None, max_length=256)


class Language(CanonicalExtraction):
    local_id: LocalId
    language_id: UUID | None = None
    iso_code: str | None = Field(
        default=None, pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$"
    )
    name: ShortText


class Location(CanonicalExtraction):
    local_id: LocalId
    location_id: UUID | None = None
    city: str | None = Field(default=None, max_length=256)
    region: str | None = Field(default=None, max_length=256)
    country_code: str | None = Field(default=None, pattern=r"^[A-Za-z]{2,3}$")

    @model_validator(mode="after")
    def at_least_one_value(self) -> Self:
        if not any((self.city, self.region, self.country_code)):
            raise ValueError("location requires at least one value")
        return self


class Certification(CanonicalExtraction):
    local_id: LocalId
    certification_id: UUID | None = None
    name: ShortText
    issuer: ShortText


class CandidateRole(ProfileModel):
    role_ref: LocalId
    from_date: date | None = None
    to_date: date | None = None
    is_current: bool = False

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.from_date and self.to_date and self.to_date < self.from_date:
            raise ValueError("employment to_date precedes from_date")
        if self.is_current and self.to_date is not None:
            raise ValueError("current employment cannot have to_date")
        return self


class RoleOrganization(ProfileModel):
    role_ref: LocalId
    organization_ref: LocalId


class CandidateSkill(ProfileModel):
    skill_ref: LocalId
    proficiency: str | None = Field(default=None, max_length=64)
    proficiency_canonical_name: str | None = Field(default=None, max_length=64)
    proficiency_observed_value: str | None = Field(default=None, max_length=64)
    proficiency_extraction_confidence: float | None = Field(default=None, ge=0, le=1)


class RoleSkill(ProfileModel):
    role_ref: LocalId
    skill_ref: LocalId
    is_primary: bool | None = None


class CandidateProject(ProfileModel):
    project_ref: LocalId


class ProjectSkill(ProfileModel):
    project_ref: LocalId
    skill_ref: LocalId
    is_primary: bool | None = None


class CandidateLanguage(ProfileModel):
    language_ref: LocalId
    proficiency: str | None = Field(default=None, max_length=64)
    proficiency_canonical_name: str | None = Field(default=None, max_length=64)
    proficiency_observed_value: str | None = Field(default=None, max_length=64)
    proficiency_extraction_confidence: float | None = Field(default=None, ge=0, le=1)
    is_native: bool | None = None


class CandidateLocation(ProfileModel):
    location_ref: LocalId


class CandidateCertification(ProfileModel):
    certification_ref: LocalId
    credential_id: str | None = Field(default=None, max_length=256)
    issue_date: date | None = None
    expiry_date: date | None = None
    credential_url: AnyHttpUrl | None = None

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.issue_date and self.expiry_date and self.expiry_date < self.issue_date:
            raise ValueError("certification expiry_date precedes issue_date")
        return self


class LLMProfile(ProfileModel):
    schema_version: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    candidate: LLMCandidate
    roles: list[LLMRole] = Field(default_factory=list, max_length=100)
    organizations: list[Organization] = Field(default_factory=list, max_length=100)
    projects: list[LLMProject] = Field(default_factory=list, max_length=100)
    skills: list[Skill] = Field(default_factory=list, max_length=500)
    languages: list[Language] = Field(default_factory=list, max_length=100)
    locations: list[Location] = Field(default_factory=list, max_length=50)
    certifications: list[Certification] = Field(default_factory=list, max_length=200)
    candidate_roles: list[CandidateRole] = Field(default_factory=list, max_length=100)
    role_organizations: list[RoleOrganization] = Field(
        default_factory=list, max_length=200
    )
    candidate_skills: list[CandidateSkill] = Field(default_factory=list, max_length=500)
    role_skills: list[RoleSkill] = Field(default_factory=list, max_length=1000)
    candidate_projects: list[CandidateProject] = Field(
        default_factory=list, max_length=100
    )
    project_skills: list[ProjectSkill] = Field(default_factory=list, max_length=1000)
    candidate_languages: list[CandidateLanguage] = Field(
        default_factory=list, max_length=100
    )
    candidate_locations: list[CandidateLocation] = Field(
        default_factory=list, max_length=50
    )
    candidate_certifications: list[CandidateCertification] = Field(
        default_factory=list, max_length=200
    )

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        entity_sets = {
            "role": self._unique(self.roles),
            "organization": self._unique(self.organizations),
            "project": self._unique(self.projects),
            "skill": self._unique(self.skills),
            "language": self._unique(self.languages),
            "location": self._unique(self.locations),
            "certification": self._unique(self.certifications),
        }
        refs: list[tuple[str, str]] = []
        refs += [("role", item.role_ref) for item in self.candidate_roles]
        refs += [("role", item.role_ref) for item in self.role_organizations]
        refs += [
            ("organization", item.organization_ref) for item in self.role_organizations
        ]
        refs += [("skill", item.skill_ref) for item in self.candidate_skills]
        refs += [("role", item.role_ref) for item in self.role_skills]
        refs += [("skill", item.skill_ref) for item in self.role_skills]
        refs += [("project", item.project_ref) for item in self.candidate_projects]
        refs += [("project", item.project_ref) for item in self.project_skills]
        refs += [("skill", item.skill_ref) for item in self.project_skills]
        refs += [("language", item.language_ref) for item in self.candidate_languages]
        refs += [("location", item.location_ref) for item in self.candidate_locations]
        refs += [
            ("certification", item.certification_ref)
            for item in self.candidate_certifications
        ]
        for entity_type, local_id in refs:
            if local_id not in entity_sets[entity_type]:
                raise ValueError(f"dangling {entity_type} reference")
        self._reject_duplicate_relationships()
        return self

    @staticmethod
    def _unique(items: list[ProfileModel]) -> set[str]:
        values = [str(item.local_id) for item in items]
        if len(values) != len(set(values)):
            raise ValueError("duplicate source-local entity identifier")
        return set(values)

    def _reject_duplicate_relationships(self) -> None:
        collections = [
            (self.candidate_roles, ("role_ref",)),
            (self.role_organizations, ("role_ref", "organization_ref")),
            (self.candidate_skills, ("skill_ref",)),
            (self.role_skills, ("role_ref", "skill_ref")),
            (self.candidate_projects, ("project_ref",)),
            (self.project_skills, ("project_ref", "skill_ref")),
            (self.candidate_languages, ("language_ref",)),
            (self.candidate_locations, ("location_ref",)),
            (self.candidate_certifications, ("certification_ref",)),
        ]
        for items, fields in collections:
            keys = [tuple(getattr(item, field) for field in fields) for item in items]
            if len(keys) != len(set(keys)):
                raise ValueError("duplicate relationship reference")


class ParsedProfile(LLMProfile):
    candidate: Candidate  # type: ignore[assignment]
    roles: list[Role] = Field(default_factory=list, max_length=100)  # type: ignore[assignment]
    projects: list[Project] = Field(default_factory=list, max_length=100)  # type: ignore[assignment]

    @classmethod
    def from_llm(
        cls,
        payload: LLMProfile,
        *,
        candidate_id: UUID,
        telegram_id: int,
        document_id: UUID,
    ) -> ParsedProfile:
        data = payload.model_dump(mode="python")
        data["candidate"] = {
            **data["candidate"],
            "candidate_id": candidate_id,
            "telegram_id": telegram_id,
        }
        for field, key in (("roles", "role_id"), ("projects", "project_id")):
            for item in data[field]:
                item[key] = item.get(key) or uuid5(
                    candidate_id, f"{document_id}:{field}:{item['local_id']}"
                )
        for field, key in (
            ("organizations", "organization_id"),
            ("skills", "skill_id"),
            ("languages", "language_id"),
            ("locations", "location_id"),
            ("certifications", "certification_id"),
        ):
            for item in data[field]:
                item[key] = item[key] or uuid5(
                    candidate_id, f"{document_id}:{field}:{item['local_id']}"
                )
        return cls.model_validate(data)


class SafeCandidate(ProfileModel):
    """Candidate entity with PII-sensitive fields removed for public API responses."""

    candidate_id: UUID
    full_name: ShortText
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=64)
    headline: str | None = Field(default=None, max_length=512)
    summary: str | None = Field(default=None, max_length=10_000)


class SafeParsedProfile(LLMProfile):
    """ParsedProfile variant for status responses with telegram_id redacted (PII protection)."""

    candidate: SafeCandidate  # type: ignore[assignment]
    roles: list[Role] = Field(default_factory=list, max_length=100)  # type: ignore[assignment]
    projects: list[Project] = Field(default_factory=list, max_length=100)  # type: ignore[assignment]

    @classmethod
    def from_parsed_profile(cls, profile: ParsedProfile) -> SafeParsedProfile:
        """Create a safe copy excluding telegram_id from the candidate."""
        data = profile.model_dump(mode="python")
        candidate_data = {k: v for k, v in data["candidate"].items() if k != "telegram_id"}
        data["candidate"] = candidate_data
        return cls.model_validate(data)


__all__ = ["LLMProfile", "ParsedProfile", "SafeParsedProfile", "SafeCandidate"]
