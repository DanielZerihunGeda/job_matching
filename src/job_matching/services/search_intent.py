"""Alias-aware intent resolution and deterministic search-plan compilation."""

from __future__ import annotations

from job_matching.schemas.matching import (
    CanonicalComponents,
    ExperienceRequirement,
    LocationRequirement,
    PlanSignal,
    RawSearchIntent,
    ResolvedRequirement,
    ResolvedSearchIntent,
    SearchPlan,
    SemanticQuery,
    TextRequirement,
)
from job_matching.services.aliases import AliasResolution, AliasResolver

SEARCH_PLAN_VERSION = "candidate-search-plan-v1"

_HARD_LOCATION_TYPES = frozenset({"country", "region", "city", "location"})
_DEFAULT_WEIGHTS = {
    "skill": 1.0,
    "certification": 1.0,
    "certification_issuer": 0.5,
    "language": 0.75,
    "country": 1.0,
    "region": 1.0,
    "city": 1.0,
    "location": 1.0,
    "role_title": 1.25,
    "industry": 0.75,
    "employment_type": 0.5,
    "proficiency": 0.5,
    "experience": 1.0,
    "role_meaning": 1.25,
    "project_meaning": 1.0,
}


class SearchIntentResolver:
    def __init__(self, aliases: AliasResolver) -> None:
        self.aliases = aliases

    def resolve(self, raw: RawSearchIntent) -> ResolvedSearchIntent:
        resolved = [self._resolve_requirement(item) for item in raw.requirements]
        unresolved: list = [
            item
            for item in resolved
            if item.strength == "mandatory" and item.resolution_status != "resolved"
        ]
        unresolved.extend(
            item for item in raw.unsupported_requirements if item.strength == "mandatory"
        )
        return ResolvedSearchIntent(
            schema_version=raw.schema_version,
            requirements=resolved,
            semantic_requirements=raw.semantic_requirements,
            unsupported_requirements=raw.unsupported_requirements,
            unresolved_mandatory_requirements=unresolved,
            alias_catalog_version=self.aliases.catalog.catalog_version,
            normalizer_version=self.aliases.catalog.normalizer_version,
        )

    def resolve_with_alias_resolutions(
        self, raw: RawSearchIntent, decisions: dict[int, AliasResolution]
    ) -> ResolvedSearchIntent:
        """Resolve structured fields while using graph decisions for text domains."""

        resolved = [
            self._from_alias(item, decisions[index])
            if isinstance(item, TextRequirement) and index in decisions
            else self._resolve_requirement(item)
            for index, item in enumerate(raw.requirements)
        ]
        unresolved: list = [
            item
            for item in resolved
            if item.strength == "mandatory" and item.resolution_status != "resolved"
        ]
        unresolved.extend(
            item for item in raw.unsupported_requirements if item.strength == "mandatory"
        )
        return ResolvedSearchIntent(
            schema_version=raw.schema_version,
            requirements=resolved,
            semantic_requirements=raw.semantic_requirements,
            unsupported_requirements=raw.unsupported_requirements,
            unresolved_mandatory_requirements=unresolved,
            alias_catalog_version="neo4j-domain-aliases-v1",
            normalizer_version=self.aliases.catalog.normalizer_version,
        )

    def _resolve_requirement(self, requirement):
        if isinstance(requirement, ExperienceRequirement):
            components = CanonicalComponents(
                minimum_years=requirement.raw_value.minimum_years,
                maximum_years=requirement.raw_value.maximum_years,
            )
            return self._structured(requirement, components)
        if isinstance(requirement, LocationRequirement):
            return self._location(requirement)
        assert isinstance(requirement, TextRequirement)
        decision = self.aliases.resolve(requirement.requirement_type, requirement.raw_value)
        return self._from_alias(requirement, decision)

    def _location(self, requirement: LocationRequirement) -> ResolvedRequirement:
        value = requirement.raw_value
        country = self.aliases.resolve("country", value.country) if value.country else None
        context = {}
        if country and country.status == "resolved":
            context["countryCode"] = country.canonical_display or ""
        region = self.aliases.resolve("region", value.region, context=context) if value.region else None
        if region and region.status == "resolved":
            context["regionKey"] = region.canonical_key or ""
            context.setdefault("countryCode", region.metadata.get("countryCode", ""))
        city = self.aliases.resolve("city", value.city, context=context) if value.city else None
        decisions = [item for item in (country, region, city) if item is not None]
        statuses = {item.status for item in decisions}
        status = "ambiguous" if "ambiguous" in statuses else "unresolved" if "unresolved" in statuses else "resolved"
        confidence = min((item.confidence for item in decisions), default=0)
        methods = {item.method for item in decisions}
        method = next(iter(methods)) if len(methods) == 1 else "structured"
        if status != "resolved":
            method = status
        display = ", ".join(
            item.canonical_display for item in (city, region, country) if item and item.canonical_display
        ) or None
        return ResolvedRequirement(
            original=requirement,
            canonical_value=display,
            canonical_components=CanonicalComponents(
                city_key=city.canonical_key if city else None,
                region_key=region.canonical_key if region else None,
                country_key=country.canonical_key if country else None,
            ),
            resolution_status=status,
            resolution_method=method,
            resolution_confidence=confidence,
            alias_catalog_version=self.aliases.catalog.catalog_version,
            normalizer_version=self.aliases.catalog.normalizer_version,
            source_text=requirement.source_text,
            strength=requirement.strength,
        )

    def _structured(self, requirement, components: CanonicalComponents) -> ResolvedRequirement:
        return ResolvedRequirement(
            original=requirement,
            canonical_components=components,
            resolution_status="resolved",
            resolution_method="structured",
            resolution_confidence=1,
            alias_catalog_version=self.aliases.catalog.catalog_version,
            normalizer_version=self.aliases.catalog.normalizer_version,
            source_text=requirement.source_text,
            strength=requirement.strength,
        )

    def _from_alias(self, requirement, decision: AliasResolution) -> ResolvedRequirement:
        return ResolvedRequirement(
            original=requirement,
            canonical_key=decision.canonical_key,
            canonical_value=decision.canonical_display,
            resolution_status=decision.status,
            resolution_method=decision.method,
            resolution_confidence=decision.confidence,
            alias_catalog_version=decision.catalog_version,
            normalizer_version=decision.normalizer_version,
            source_text=requirement.source_text,
            strength=requirement.strength,
        )


def compile_search_plan(intent: ResolvedSearchIntent) -> SearchPlan:
    hard: list[PlanSignal] = []
    structured: list[PlanSignal] = []
    for index, requirement in enumerate(intent.requirements):
        if requirement.resolution_status != "resolved":
            continue
        kind = requirement.original.requirement_type
        signal = PlanSignal(
            signal_id=f"structured-{index:03d}",
            requirement_type=kind,
            canonical_key=requirement.canonical_key,
            canonical_value=requirement.canonical_value,
            canonical_components=requirement.canonical_components,
            strength=requirement.strength,
            weight=requirement.original.requested_weight or _DEFAULT_WEIGHTS[kind],
            source_text=requirement.source_text,
        )
        if requirement.strength == "mandatory" and kind in _HARD_LOCATION_TYPES:
            hard.append(signal)
        else:
            structured.append(signal)
    semantic = [
        SemanticQuery(
            signal_id=f"semantic-{index:03d}",
            target="role" if item.requirement_type == "role_meaning" else "project",
            query=item.query,
            strength=item.strength,
            weight=item.requested_weight or _DEFAULT_WEIGHTS[item.requirement_type],
            source_text=item.source_text,
        )
        for index, item in enumerate(intent.semantic_requirements)
    ]
    return SearchPlan(
        plan_version=SEARCH_PLAN_VERSION,
        intent_schema_version=intent.schema_version,
        alias_catalog_version=intent.alias_catalog_version,
        normalizer_version=intent.normalizer_version,
        complete=not intent.unresolved_mandatory_requirements,
        hard_constraints=hard,
        structured_signals=structured,
        semantic_queries=semantic,
        unresolved_mandatory_requirements=intent.unresolved_mandatory_requirements,
    )


__all__ = ["SEARCH_PLAN_VERSION", "SearchIntentResolver", "compile_search_plan"]
