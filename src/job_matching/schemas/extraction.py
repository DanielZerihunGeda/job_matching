"""The CV-shaped provider contract and deterministic graph construction."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field, field_validator

from .profile import (
    ExperiencePeriod,
    LLMCandidate,
    ParsedProfile,
    ProfileFacts,
    ProfileModel,
    ShortText,
)
from .vocabulary import (
    Category,
    Engagement,
    Evidence,
    Fluency,
    Level,
    ProjectKind,
    issuer_name,
)


class Named(ProfileModel):
    aliases: list[ShortText] = Field(
        default_factory=list,
        description="Well-known short or alternate names of this thing (js → JavaScript).",
    )


class CVSkill(Named):
    name: ShortText = Field(
        description="Tool, language, framework, method or domain the person used, by its standard name."
    )
    category: Category = Field(None, description="Kind of skill.")
    evidence: Evidence = Field(
        "stated",
        description="Stated when named, inferred when clearly implied by the work described.",
    )


class CVOrganization(Named):
    name: ShortText = Field(
        description="Company that employed or paid the person, by its common trading name."
    )


class CVPeriod(ExperiencePeriod):
    from_date: date | None = Field(
        None,
        alias="from",
        description="First day of this stretch, using the first day of a named month or year.",
    )
    to_date: date | None = Field(
        None, alias="to", description="End date, null for current work."
    )
    is_current: bool = Field(
        False, description="Whether the person still works in this role."
    )
    engagement_type: Engagement = Field(
        None, description="How the person worked in this period."
    )
    seniority: Level = Field(None, description="Level of the role in this period.")


class CVProject(ProfileModel):
    name: ShortText = Field(
        description="The work as a reusable capability anyone in the field could share: an action and a general object, such as 'Fine-tune LLM models', 'Integrate enterprise business systems' or 'Build ETL pipelines and data warehouses'. Products and tools belong in skills."
    )
    project_type: ProjectKind = Field(
        None, description="Setting in which the work was done."
    )
    description: str | None = Field(
        None,
        max_length=300,
        description="1–3 sentences, ≤ 300 characters: the general problem type and technique, worded to fit anyone who has done this kind of work in any industry.",
    )
    skills: list[CVSkill] = Field(
        default_factory=list, max_length=500, description="Skills used on this project."
    )


class CVRole(Named):
    title: ShortText = Field(
        description="Job title by its standard name, without seniority words."
    )
    organization: CVOrganization | None = Field(
        None,
        description="Employer or named client, null for independent work with an unnamed client.",
    )
    periods: list[CVPeriod] = Field(
        default_factory=list,
        max_length=100,
        description="Each continuous stretch in the role, with dates, current status, engagement type and seniority.",
    )
    skills: list[CVSkill] = Field(
        default_factory=list,
        max_length=500,
        description="Skills tied to the job in general rather than to one of its projects.",
    )
    projects: list[CVProject] = Field(
        default_factory=list,
        max_length=100,
        description="Every distinct piece of work described in this job's text, one entry each. Text that joins different kinds of work, such as a data pipeline and a dashboard, gives one entry for each, and each entry covers one kind of work.",
    )


class CVLanguage(Named):
    name: ShortText = Field(description="Human language the person speaks.")
    proficiency: Fluency = Field(
        None, description="How well the person speaks the language."
    )


class CVCertification(Named):
    name: ShortText = Field(description="Name of the credential.")
    issuer: Annotated[ShortText | None, BeforeValidator(issuer_name)] = Field(
        None, description="Issuing body when the CV names one."
    )


class CVLocation(ProfileModel):
    city: ShortText | None = Field(None, description="City where the person lives now.")
    country: ShortText = Field(
        description="Country of residence, including the country of a well-known city."
    )

    @field_validator("city", "country")
    @classmethod
    def geographic(cls, value: str | None) -> str | None:
        if value and (
            value.lower().startswith(("remote", "utc", "gmt"))
            or value.lower() in {"unknown", "n/a", "/", "worldwide"}
        ):
            raise ValueError("expected a geographic name")
        return value


class CVExtraction(ProfileModel):
    schema_version: Literal["candidate-profile-v2"] = Field(
        description="Profile schema version requested in the instructions."
    )
    candidate: LLMCandidate = Field(description="Person described by the CV.")
    location: CVLocation | None = Field(
        None, description="City and country where the person lives now."
    )
    roles: list[CVRole] = Field(
        default_factory=list, max_length=100, description="Jobs from the experience section, each with an employer, client or dates."
    )
    projects: list[CVProject] = Field(
        default_factory=list,
        max_length=100,
        description="Pieces of work the CV lists outside any job, such as in a projects section.",
    )
    skills: list[CVSkill] = Field(
        default_factory=list,
        max_length=500,
        description="Skills listed in the skills section.",
    )
    languages: list[CVLanguage] = Field(
        default_factory=list,
        max_length=100,
        description="Human languages the person speaks, with proficiency.",
    )
    certifications: list[CVCertification] = Field(
        default_factory=list,
        max_length=200,
        description="Credentials, with their issuing bodies when named.",
    )


def to_parsed_profile(
    extraction: CVExtraction, *, candidate_id: UUID, telegram_id: int, document_id: UUID
) -> ParsedProfile:
    from job_matching.services.normalization import normalize_text

    from .profile import (
        CandidateCertification,
        CandidateLanguage,
        CandidateLocation,
        CandidateProject,
        CandidateRole,
        CandidateSkill,
        Certification,
        Language,
        Location,
        Organization,
        Project,
        ProjectSkill,
        Role,
        RoleOrganization,
        RoleProject,
        RoleSkill,
        Skill,
    )

    facts = ProfileFacts(
        schema_version=extraction.schema_version, candidate=extraction.candidate
    )
    skills: dict[str, tuple[Skill, CandidateSkill]] = {}
    organizations: dict[str, Organization] = {}

    def add_skills(items: list[CVSkill]) -> list[str]:
        refs: dict[str, None] = {}
        for item in items:
            key = normalize_text(item.name)
            if key not in skills:
                skill = Skill(
                    local_id=f"skill-{len(skills) + 1}",
                    name=item.name,
                    category=item.category,
                    aliases=item.aliases,
                )
                link = CandidateSkill(skill_ref=skill.local_id, evidence=item.evidence)
                skills[key] = (skill, link)
                facts.skills.append(skill)
                facts.candidate_skills.append(link)
            skill, link = skills[key]
            skill.aliases = list(dict.fromkeys(skill.aliases + item.aliases))
            skill.category = skill.category or item.category
            if item.evidence == "stated":
                link.evidence = "stated"
            refs[skill.local_id] = None
        return list(refs)

    def add_project(item: CVProject, role_ref: str | None = None) -> None:
        ref = f"project-{len(facts.projects) + 1}"
        facts.projects.append(
            Project(
                local_id=ref,
                name=item.name,
                project_type=item.project_type,
                description=item.description,
            )
        )
        if role_ref:
            facts.role_projects.append(RoleProject(role_ref=role_ref, project_ref=ref))
        # Shared Roles cannot say whose work this is, so the Candidate always links.
        facts.candidate_projects.append(CandidateProject(project_ref=ref))
        for skill_ref in add_skills(item.skills):
            facts.project_skills.append(
                ProjectSkill(project_ref=ref, skill_ref=skill_ref)
            )

    add_skills(extraction.skills)
    for index, role in enumerate(extraction.roles, 1):
        ref = f"role-{index}"
        facts.roles.append(
            Role(
                local_id=ref,
                title=role.title,
                aliases=role.aliases,
            )
        )
        if org := role.organization:
            key = normalize_text(org.name)
            if key not in organizations:
                organizations[key] = Organization(
                    local_id=f"org-{len(organizations) + 1}",
                    name=org.name,
                    aliases=org.aliases,
                )
                facts.organizations.append(organizations[key])
            entity = organizations[key]
            entity.aliases = list(dict.fromkeys(entity.aliases + org.aliases))
            facts.role_organizations.append(
                RoleOrganization(role_ref=ref, organization_ref=entity.local_id)
            )
        for period in role.periods:
            facts.candidate_roles.append(
                CandidateRole(role_ref=ref, **period.model_dump())
            )
        for skill_ref in add_skills(role.skills):
            facts.role_skills.append(RoleSkill(role_ref=ref, skill_ref=skill_ref))
        for project in role.projects:
            add_project(project, ref)
    for project in extraction.projects:
        add_project(project)
    for index, language in enumerate(extraction.languages, 1):
        ref = f"language-{index}"
        facts.languages.append(
            Language(local_id=ref, name=language.name, aliases=language.aliases)
        )
        facts.candidate_languages.append(
            CandidateLanguage(
                language_ref=ref,
                proficiency=language.proficiency,
                is_native=language.proficiency == "native",
            )
        )
    for index, cert in enumerate(extraction.certifications, 1):
        ref = f"cert-{index}"
        facts.certifications.append(Certification(local_id=ref, **cert.model_dump()))
        facts.candidate_certifications.append(
            CandidateCertification(certification_ref=ref)
        )
    if extraction.location:
        facts.locations.append(
            Location(local_id="location-1", **extraction.location.model_dump())
        )
        facts.candidate_locations.append(CandidateLocation(location_ref="location-1"))
    return ParsedProfile.from_facts(
        facts,
        candidate_id=candidate_id,
        telegram_id=telegram_id,
        document_id=document_id,
    )
