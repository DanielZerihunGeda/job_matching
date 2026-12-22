"""Closed CV vocabularies shared by extraction and the snapshot contract."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BeforeValidator, ValidationInfo


class Seniority(StrEnum):
    INTERN = "intern"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    LEAD = "lead"
    STAFF = "staff"
    PRINCIPAL = "principal"


class EngagementType(StrEnum):
    FULL_TIME = "full-time"
    PART_TIME = "part-time"
    CONTRACT = "contract"
    FREELANCE = "freelance"
    SELF_EMPLOYED = "self-employed"
    INTERNSHIP = "internship"


class SkillCategory(StrEnum):
    LANGUAGE = "language"
    FRAMEWORK = "framework"
    LIBRARY = "library"
    TOOL = "tool"
    PLATFORM = "platform"
    DATABASE = "database"
    METHOD = "method"
    DOMAIN = "domain"
    SOFT = "soft"


class ProjectType(StrEnum):
    PROFESSIONAL = "professional"
    PERSONAL = "personal"
    ACADEMIC = "academic"
    OPEN_SOURCE = "open-source"


class Proficiency(StrEnum):
    NATIVE = "native"
    FLUENT = "fluent"
    PROFESSIONAL = "professional"
    CONVERSATIONAL = "conversational"
    BASIC = "basic"


def vocabulary(enum: type[StrEnum], **aliases: str):
    def parse(value: object, info: ValidationInfo) -> StrEnum | None:
        if value is None:
            return None
        token = "-".join(str(value).strip(". ").lower().replace("_", " ").split())
        try:
            return enum(aliases.get(token, token))
        except ValueError:
            if info.context is not None:
                path = info.context.get("path", "")
                info.context.setdefault("warnings", []).append(
                    f"{path}{info.field_name}: unknown {enum.__name__}"
                )
            return None

    return BeforeValidator(parse)


Level = Annotated[
    Seniority | None,
    vocabulary(
        Seniority,
        sr="senior",
        snr="senior",
        jr="junior",
        jnr="junior",
        i="junior",
        ii="mid",
        iii="senior",
        **{"mid-level": "mid"},
    ),
]
Engagement = Annotated[
    EngagementType | None,
    vocabulary(
        EngagementType,
        ft="full-time",
        fte="full-time",
        pt="part-time",
        contractor="contract",
        intern="internship",
    ),
]
Fluency = Annotated[
    Proficiency | None,
    vocabulary(
        Proficiency,
        c1="fluent",
        c2="fluent",
        b2="professional",
        b1="conversational",
        a1="basic",
        a2="basic",
        advanced="fluent",
        **{"mother-tongue": "native"},
    ),
]
Category = Annotated[
    SkillCategory | None,
    vocabulary(
        SkillCategory,
        lib="library",
        db="database",
        lang="language",
        **{"soft-skill": "soft"},
    ),
]
ProjectKind = Annotated[ProjectType | None, vocabulary(ProjectType, oss="open-source")]
Evidence = Literal["stated", "inferred"]


def issuer_name(value: object) -> object:
    if isinstance(value, str) and value.strip().casefold() in {
        "",
        "/",
        "-",
        "—",
        "n/a",
        "na",
        "none",
        "unknown",
    }:
        return None
    return value
