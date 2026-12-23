"""Isolate invalid provider items without echoing input into retry messages."""

from typing import Any

from pydantic import ValidationError

from job_matching.schemas.extraction import (
    CVCertification,
    CVExtraction,
    CVLanguage,
    CVLocation,
    CVOrganization,
    CVPeriod,
    CVProject,
    CVRole,
    CVSkill,
)
from job_matching.schemas.profile import LLMCandidate, ProfileModel
from job_matching.services.aliases import get_default_alias_resolver
from job_matching.services.normalization import normalize_text


# Words CVs use where an employer would go when there was none.
_NO_EMPLOYER = {
    "independent",
    "freelance",
    "freelancer",
    "self employed",
    "various clients",
    "n a",
}


def _names_employer(value: Any) -> bool:
    name = value.get("name") if isinstance(value, dict) else value
    return bool(name) and normalize_text(str(name)) not in _NO_EMPLOYER


def envelope_errors(payload: Any, version: str) -> tuple[str, ...]:
    errors = []
    if not isinstance(payload, dict) or payload.get("schema_version") != version:
        errors.append(f"schema_version: expected {version}")
    candidate = payload.get("candidate") if isinstance(payload, dict) else None
    name = candidate.get("full_name") if isinstance(candidate, dict) else None
    if not isinstance(name, str) or not name.strip():
        errors.append("candidate.full_name: Field required")
    return tuple(errors)


class CVValidator:
    """One instance per generation. Enforce aggregate snapshot limits across nested lists."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.dropped = 0
        self.remaining = {
            "roles": 100,
            "projects": 100,
            "periods": 100,
            "languages": 100,
            "certifications": 200,
            "roles.skills": 1000,
            "projects.skills": 1000,
        }
        self.skills: set[str] = set()
        # Work found under an entry that turned out not to be a job.
        self.unheld: list[Any] = []

    def drop(self, path: str, reason: str) -> None:
        self.warnings.append(f"{path}: {reason}")
        self.dropped += 1

    def item[T: ProfileModel](self, model: type[T], raw: Any, path: str) -> T | None:
        try:
            return model.model_validate(
                raw, context={"warnings": self.warnings, "path": path + "."}
            )
        except ValidationError as error:
            detail = error.errors(include_input=False, include_context=False)[0]
            # Extra keys are provider input too.
            if detail["type"] != "extra_forbidden":
                path += "".join(f".{field}" for field in detail["loc"])
            self.drop(path, detail["msg"])
            return None

    def children(
        self, data: dict, path: str, parent: str, key: str, model: type[ProfileModel]
    ) -> list:
        entries = data.get(key, [])
        if not isinstance(entries, list):
            self.drop(path + key, "expected an array")
            return []
        items = []
        starts = set()
        budget = f"{parent}.skills" if parent and key == "skills" else key
        for index, raw in enumerate(entries):
            here = f"{path}{key}[{index}]"
            if self.remaining.get(budget) == 0 or (
                key == "skills" and len(items) >= 500
            ):
                self.drop(here, "item limit reached")
                continue
            if isinstance(raw, dict) and key in {"roles", "projects"}:
                # Validate the parent before spending any child budget.
                header = {
                    k: v
                    for k, v in raw.items()
                    if k not in {"organization", "periods", "projects", "skills"}
                }
                item = self.item(model, header, here)
                if isinstance(item, CVRole):
                    employed = _names_employer(raw.get("organization"))
                    if not employed and not raw.get("periods"):
                        # A headline or a listed project, not a job that was held.
                        self.drop(here, "expected an employer or dates")
                        if isinstance(raw.get("projects"), list):
                            self.unheld.extend(raw["projects"])
                        continue
                    if employed:
                        item.organization = self.item(
                            CVOrganization, raw["organization"], here + ".organization"
                        )
                    item.periods = self.children(
                        raw, here + ".", key, "periods", CVPeriod
                    )
                    item.projects = self.children(
                        raw, here + ".", key, "projects", CVProject
                    )
                if isinstance(item, (CVRole, CVProject)):
                    item.skills = self.children(raw, here + ".", key, "skills", CVSkill)
            else:
                item = self.item(model, raw, here)
            if item is None:
                continue
            if isinstance(item, CVPeriod):
                if item.from_date in starts:
                    self.drop(here, "duplicate period start")
                    continue
                starts.add(item.from_date)
            if isinstance(item, CVSkill):
                name = normalize_text(item.name)
                if len(self.skills) >= 500 and name not in self.skills:
                    self.drop(here, "skill limit reached")
                    continue
                self.skills.add(name)
            items.append(item)
            if budget in self.remaining:
                self.remaining[budget] -= 1
        return items

    def validate(self, payload: dict) -> CVExtraction:
        source = payload["candidate"]
        name = source["full_name"].strip()
        if len(name) > 256:
            self.warnings.append("candidate.full_name: truncated to 256 characters")
        candidate = LLMCandidate(full_name=name[:256])
        for field in ("email", "phone", "headline", "summary"):
            if source.get(field) is not None:
                value = self.item(
                    LLMCandidate,
                    {"full_name": candidate.full_name, field: source[field]},
                    "candidate",
                )
                if value:
                    setattr(candidate, field, getattr(value, field))
        location = None
        if payload.get("location") is not None:
            location = self.item(CVLocation, payload["location"], "location")
            if location:
                country = get_default_alias_resolver().resolve(
                    "country", location.country
                )
                if country.canonical_display:
                    location.country = country.canonical_display
                else:
                    self.drop("location.country", "expected a recognized country")
                    location = None
        roles = self.children(payload, "", "", "roles", CVRole)
        if self.unheld and not payload.get("projects"):
            # With a projects section present, these repeat its entries.
            payload = {**payload, "projects": self.unheld}
        return CVExtraction(
            schema_version=payload["schema_version"],
            candidate=candidate,
            location=location,
            skills=self.children(payload, "", "", "skills", CVSkill),
            roles=roles,
            projects=self.children(payload, "", "", "projects", CVProject),
            languages=self.children(payload, "", "", "languages", CVLanguage),
            certifications=self.children(
                payload, "", "", "certifications", CVCertification
            ),
        )
