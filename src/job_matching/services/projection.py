"""Atomic, parameterized, replay-safe Neo4j candidate graph projection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from neo4j import unit_of_work
from neo4j.exceptions import (
    AuthError,
    ConstraintError,
    Neo4jError,
    ServiceUnavailable,
    SessionExpired,
    TransientError,
)

from job_matching.core.config import Neo4jSettings
from job_matching.db import Neo4jConnector
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas import ParsedProfile
from job_matching.services.aliases import (
    AliasResolver,
    canonical_key,
    get_default_alias_resolver,
    normalized_aliases,
)
from job_matching.services.normalization import (
    NORMALIZER_VERSION,
    EntityComparison,
    ResolutionCandidate,
    ResolutionDecision,
    choose_fuzzy,
    composite,
    normalize_iso,
    normalize_text,
    normalize_url,
)
from job_matching.tracing import register_name, set_trace, stage

_CANDIDATES = "CYPHER 25 MATCH (n:%s {lookupBucket:$bucket}) RETURN n.%s AS entityId, n.%s AS normalizedValue ORDER BY n.%s,n.%s LIMIT $limit"

PROJECTION_QUERY = """CYPHER 25
MERGE (candidate:Candidate {telegramId: $candidate.telegramId})
ON CREATE SET candidate.candidateId = $candidate.candidateId
SET candidate.fullName = $candidate.fullName,
    candidate.email = $candidate.email,
    candidate.phone = $candidate.phone,
    candidate.headline = $candidate.headline,
    candidate.summary = $candidate.summary,
    candidate.lastSnapshotId = $snapshotId,
    candidate.lastProjectionVersion = $projectionVersion,
    candidate.normalizerVersion = $normalizerVersion
WITH candidate
CALL (candidate) {
  UNWIND $roles AS row
  MERGE (role:Role {roleId: row.roleId})
  SET role.title=row.title, role.normalizedTitle=row.normalizedTitle, role.titleCanonicalKey=row.titleCanonicalKey,
      role.titleAliases=row.titleAliases, role.titleNormalizedAliases=row.titleNormalizedAliases,
      role.description=row.description, role.employmentType=row.employmentType,
      role.employmentTypeCanonicalKey=row.employmentTypeCanonicalKey,
      role.employmentTypeAliases=row.employmentTypeAliases, role.employmentTypeNormalizedAliases=row.employmentTypeNormalizedAliases,
      role.embedding=row.embedding, role.embeddingModel=row.embeddingModel, role.embeddingDimension=row.embeddingDimension,
      role.lastSnapshotId=$snapshotId, role.lastProjectionVersion=$projectionVersion
  FOREACH (_ IN CASE WHEN row.candidateEvidence THEN [1] ELSE [] END |
    MERGE (candidate)-[rel:HAS_EXPERIENCE_IN]->(role)
    SET rel.from=row.from, rel.to=row.to, rel.isCurrent=row.isCurrent,
        rel.tenureYears=CASE WHEN row.from IS NULL THEN null ELSE toFloat(duration.between(row.from,coalesce(row.to,date())).months)/12.0 END,
        rel.lastSnapshotId=$snapshotId)
  RETURN count(*) AS rolesProcessed
}
CALL (candidate) {
  UNWIND $organizations AS row
  MERGE (organization:Organization {organizationId: row.organizationId})
  SET organization.name=row.name, organization.normalizedName=row.normalizedName, organization.lookupBucket=row.lookupBucket,
      organization.entityType=row.entityType, organization.industry=row.industry,
      organization.industryCanonicalKey=row.industryCanonicalKey, organization.website=row.website,
      organization.industryAliases=row.industryAliases, organization.industryNormalizedAliases=row.industryNormalizedAliases,
      organization.resolutionMethod=row.resolutionMethod, organization.resolutionScore=row.resolutionScore,
      organization.resolutionThreshold=$fuzzyThreshold,
      organization.normalizerVersion=$normalizerVersion, organization.lastSnapshotId=$snapshotId
  RETURN count(*) AS organizationsProcessed
}
CALL (candidate) {
  UNWIND $roleOrganizations AS row
  MATCH (role:Role {roleId: row.roleId}), (organization:Organization {organizationId: row.organizationId})
  MERGE (role)-[rel:HAS_EXPERIENCE_AT]->(organization)
  SET rel.organizationTenureYears=CASE WHEN row.from IS NULL THEN null ELSE toFloat(duration.between(row.from,coalesce(row.to,date())).months)/12.0 END,
      rel.lastSnapshotId=$snapshotId
  RETURN count(*) AS roleOrganizationsProcessed
}
CALL (candidate) {
  UNWIND $skills AS row
  MERGE (skill:Skill {skillId: row.skillId})
  SET skill.name=row.name, skill.canonicalKey=row.canonicalKey, skill.normalizedName=row.normalizedName, skill.aliases=row.aliases, skill.normalizedAliases=row.normalizedAliases, skill.lookupBucket=row.lookupBucket, skill.category=row.category,
      skill.resolutionMethod=row.resolutionMethod, skill.resolutionScore=row.resolutionScore,
      skill.resolutionThreshold=$fuzzyThreshold,
      skill.normalizerVersion=$normalizerVersion, skill.lastSnapshotId=$snapshotId
  FOREACH (_ IN CASE WHEN row.candidateEvidence IS NULL THEN [] ELSE [1] END |
    MERGE (candidate)-[rel:HAS_SKILL]->(skill) SET rel.proficiency=row.candidateEvidence.proficiency,
      rel.proficiencyCanonicalKey=row.candidateEvidence.proficiencyCanonicalKey,
      rel.sourceValue=row.sourceValue, rel.lastSnapshotId=$snapshotId)
  RETURN count(*) AS skillsProcessed
}
CALL (candidate) {
  UNWIND $roleSkills AS row
  MATCH (role:Role {roleId: row.roleId}), (skill:Skill {skillId: row.skillId})
  MERGE (role)-[rel:USED_SKILL]->(skill) SET rel.isPrimary=row.isPrimary, rel.lastSnapshotId=$snapshotId
  RETURN count(*) AS roleSkillsProcessed
}
CALL (candidate) {
  UNWIND $projects AS row
  MERGE (project:Project {projectId: row.projectId})
  SET project.name=row.name, project.projectType=row.projectType, project.description=row.description,
      project.startDate=row.startDate, project.endDate=row.endDate, project.embedding=row.embedding,
      project.embeddingModel=row.embeddingModel, project.embeddingDimension=row.embeddingDimension,
      project.lastSnapshotId=$snapshotId, project.lastProjectionVersion=$projectionVersion
  FOREACH (_ IN CASE WHEN row.candidateEvidence THEN [1] ELSE [] END |
    MERGE (candidate)-[rel:HAS_PROJECT_EXP]->(project) SET rel.lastSnapshotId=$snapshotId)
  RETURN count(*) AS projectsProcessed
}
CALL (candidate) {
  UNWIND $projectSkills AS row
  MATCH (project:Project {projectId: row.projectId}), (skill:Skill {skillId: row.skillId})
  MERGE (project)-[rel:USED_SKILL]->(skill) SET rel.isPrimary=row.isPrimary, rel.lastSnapshotId=$snapshotId
  RETURN count(*) AS projectSkillsProcessed
}
CALL (candidate) {
  UNWIND $languages AS row
  MERGE (language:Language {languageId: row.languageId})
  SET language.isoCode=row.isoCode, language.name=row.name, language.canonicalKey=row.canonicalKey, language.normalizedName=row.normalizedName, language.aliases=row.aliases, language.normalizedAliases=row.normalizedAliases,
      language.lookupBucket=row.lookupBucket, language.resolutionMethod=row.resolutionMethod,
      language.resolutionScore=row.resolutionScore, language.normalizerVersion=$normalizerVersion,
      language.resolutionThreshold=$fuzzyThreshold,
      language.lastSnapshotId=$snapshotId
  FOREACH (_ IN CASE WHEN row.candidateEvidence THEN [1] ELSE [] END |
    MERGE (candidate)-[rel:SPEAKS]->(language)
    SET rel.proficiency=row.proficiency, rel.proficiencyCanonicalKey=row.proficiencyCanonicalKey,
        rel.sourceValue=row.sourceValue, rel.isNative=row.isNative, rel.lastSnapshotId=$snapshotId)
  RETURN count(*) AS languagesProcessed
}
CALL (candidate) {
  UNWIND $locations AS row
  MERGE (location:Location {locationId: row.locationId})
  SET location.city=row.city, location.region=row.region, location.countryCode=row.countryCode,
      location.completeKey=row.completeKey, location.canonicalKey=row.canonicalKey, location.name=row.name, location.normalizedName=row.normalizedName, location.aliases=row.aliases, location.normalizedAliases=row.normalizedAliases,
      location.cityCanonicalKey=row.cityCanonicalKey, location.regionCanonicalKey=row.regionCanonicalKey,
      location.countryCanonicalKey=row.countryCanonicalKey, location.normalizedComposite=row.normalizedComposite,
      location.normalizedCity=row.normalizedCity, location.normalizedRegion=row.normalizedRegion,
      location.normalizedCountryCode=row.normalizedCountryCode,
      location.lookupBucket=row.lookupBucket, location.resolutionMethod=row.resolutionMethod,
      location.resolutionScore=row.resolutionScore, location.normalizerVersion=$normalizerVersion,
      location.resolutionThreshold=$fuzzyThreshold,
      location.lastSnapshotId=$snapshotId
  FOREACH (_ IN CASE WHEN row.candidateEvidence THEN [1] ELSE [] END |
    MERGE (candidate)-[rel:LOCATED_IN]->(location) SET rel.sourceValue=row.sourceValue, rel.lastSnapshotId=$snapshotId)
  RETURN count(*) AS locationsProcessed
}
CALL (candidate) {
  UNWIND $certifications AS row
  MERGE (certification:Certification {certificationId: row.certificationId})
  SET certification.name=row.name, certification.issuer=row.issuer,
      certification.canonicalKey=row.canonicalKey, certification.issuerCanonicalKey=row.issuerCanonicalKey, certification.normalizedName=row.normalizedName, certification.aliases=row.aliases, certification.normalizedAliases=row.normalizedAliases,
      certification.normalizedComposite=row.normalizedComposite, certification.lookupBucket=row.lookupBucket,
      certification.resolutionMethod=row.resolutionMethod, certification.resolutionScore=row.resolutionScore,
      certification.resolutionThreshold=$fuzzyThreshold,
      certification.normalizerVersion=$normalizerVersion, certification.lastSnapshotId=$snapshotId
  FOREACH (_ IN CASE WHEN row.candidateEvidence THEN [1] ELSE [] END |
    MERGE (candidate)-[rel:CERTIFIED_IN]->(certification)
    SET rel.credentialId=row.credentialId, rel.issueDate=row.issueDate, rel.expiryDate=row.expiryDate,
        rel.sourceValue=row.sourceValue,
        rel.credentialUrl=row.credentialUrl, rel.lastSnapshotId=$snapshotId)
  RETURN count(*) AS certificationsProcessed
}
RETURN rolesProcessed,organizationsProcessed,roleOrganizationsProcessed,skillsProcessed,
       roleSkillsProcessed,projectsProcessed,projectSkillsProcessed,languagesProcessed,
       locationsProcessed,certificationsProcessed
"""


@dataclass(frozen=True, slots=True)
class ProjectionResult:
    counts: dict[str, int]
    fuzzy_reused: int
    fuzzy_created: int


def _exact_decision(record: Any, method: str, value: str) -> ResolutionDecision:
    if not record:
        return ResolutionDecision(None, method, 1.0)
    key = record["entityId"]
    return ResolutionDecision(key, method, 1.0, (EntityComparison(1.0, value, key),))


class CandidateGraphProjector:
    def __init__(
        self,
        connector: Neo4jConnector,
        settings: Neo4jSettings,
        aliases: AliasResolver | None = None,
    ) -> None:
        self.connector = connector
        self.settings = settings
        self.aliases = aliases or get_default_alias_resolver()

    async def project(
        self, profile: ParsedProfile, *, snapshot_id: UUID, projection_version: str
    ) -> ProjectionResult:
        register_name(profile.candidate.full_name)
        set_trace(
            projection_version=projection_version,
            normalizer_version=NORMALIZER_VERSION,
            alias_catalog_version=self.aliases.catalog.catalog_version,
        )
        params = self._base_parameters(profile, snapshot_id, projection_version)

        @unit_of_work(
            timeout=self.settings.query_timeout_seconds,
            metadata={"application": "candidate-graph-projector"},
        )
        async def transaction(tx: Any) -> ProjectionResult:
            conflict = await tx.run(
                "CYPHER 25 MATCH (candidate:Candidate {telegramId:$telegramId}) RETURN candidate.candidateId AS candidateId LIMIT 1",
                telegramId=profile.candidate.telegram_id,
            )
            record = await conflict.single(strict=False)
            if record is not None and str(record["candidateId"]) != str(
                profile.candidate.candidate_id
            ):
                raise IngestionError(
                    ErrorCode.NEO4J_CONSTRAINT_CONFLICT,
                    False,
                    "candidate identity conflict",
                )
            fuzzy_reused, fuzzy_created = await self._resolve(tx, params)
            with stage("neo4j.merge") as merge:
                merge.counts(created=fuzzy_created, reused=fuzzy_reused)
                merge.input(params)
                result = await tx.run(PROJECTION_QUERY, params)
                scalar = await result.single()
                counts = {key: int(scalar[key]) for key in scalar.keys()}
                merge.output(counts)
                return ProjectionResult(counts, fuzzy_reused, fuzzy_created)

        try:
            with stage("neo4j.project", kind="chain") as projection:
                async with self.connector.session(access_mode="WRITE") as session:
                    projected = await session.execute_write(transaction)
                    projection.counts(
                        created=projected.fuzzy_created, reused=projected.fuzzy_reused
                    )
                    projection.output(projected.counts)
                    return projected
        except IngestionError:
            raise
        except ConstraintError as exc:
            raise IngestionError(
                ErrorCode.NEO4J_CONSTRAINT_CONFLICT, True, exc.code or "constraint"
            ) from exc
        except (ServiceUnavailable, SessionExpired, TransientError) as exc:
            raise IngestionError(
                ErrorCode.NEO4J_UNAVAILABLE, True, type(exc).__name__
            ) from exc
        except AuthError as exc:
            raise IngestionError(
                ErrorCode.NEO4J_UNAVAILABLE, False, "authentication"
            ) from exc
        except TimeoutError as exc:
            raise IngestionError(
                ErrorCode.NEO4J_TIMEOUT, True, type(exc).__name__
            ) from exc
        except Neo4jError as exc:
            raise IngestionError(
                ErrorCode.GRAPH_DATA_INVALID, False, exc.code or type(exc).__name__
            ) from exc

    async def explain(
        self,
        profile: ParsedProfile,
        *,
        snapshot_id: UUID,
        projection_version: str,
    ) -> set[str]:
        """Compile the write shape and reject unindexed/global-scan operators."""

        parameters = self._base_parameters(profile, snapshot_id, projection_version)
        for collection in (
            "skills",
            "organizations",
            "certifications",
            "languages",
            "locations",
        ):
            for row in parameters[collection]:
                row.setdefault("resolutionMethod", "plan_validation")
                row.setdefault("resolutionScore", 1.0)
        explained = PROJECTION_QUERY.replace("CYPHER 25\n", "CYPHER 25 EXPLAIN\n", 1)
        result = await self.connector.execute_read(explained, parameters)
        operators = self._operators(result.summary.plan)
        prohibited = {"AllNodesScan", "CartesianProduct"} & operators
        if prohibited:
            raise RuntimeError(
                f"projection plan contains prohibited operators: {sorted(prohibited)}"
            )
        return operators

    @classmethod
    def _operators(cls, plan: Any) -> set[str]:
        if plan is None:
            return set()
        if isinstance(plan, dict):
            operator = plan.get("operatorType", plan.get("operator_type", ""))
            children = plan.get("children", ())
        else:
            operator = plan.operator_type
            children = plan.children
        values = {str(operator)}
        for child in children:
            values.update(cls._operators(child))
        return values

    async def _resolve(self, tx: Any, params: dict[str, Any]) -> tuple[int, int]:
        reused = created = 0
        for collection, label, id_key in (
            ("skills", "Skill", "skillId"),
            ("certifications", "Certification", "certificationId"),
            ("organizations", "Organization", "organizationId"),
            ("languages", "Language", "languageId"),
            ("locations", "Location", "locationId"),
        ):
            for row in params[collection]:
                with stage("neo4j.entity_resolution", kind="retriever") as resolution:
                    observed = row.get("sourceValue", row.get("name"))
                    resolution.input(
                        {
                            "entity": label,
                            "observed": observed,
                            "canonical": row.get("canonicalKey"),
                        }
                    )
                    decision = await self._resolve_entity(tx, label, id_key, row)
                    if decision.entity_id:
                        row[id_key] = decision.entity_id
                        reused += 1
                    else:
                        created += 1
                    row["resolutionMethod"], row["resolutionScore"] = (
                        decision.method,
                        decision.score,
                    )
                    resolution.counts(comparedCount=len(decision.comparisons))
                    if resolution.capturing:
                        resolution.output(
                            {
                                "observed": observed,
                                "method": decision.method,
                                "decision": "reused"
                                if decision.entity_id
                                else "created",
                                "entityId": row[id_key],
                                "score": decision.score,
                                "threshold": self.settings.fuzzy_threshold,
                                "compared": [
                                    {
                                        "entityId": item.entity_id,
                                        "value": item.value,
                                        "score": item.score,
                                    }
                                    for item in decision.comparisons
                                ],
                            }
                        )
        skill_ids = {row["sourceEntityId"]: row["skillId"] for row in params["skills"]}
        organization_ids = {
            row["sourceEntityId"]: row["organizationId"]
            for row in params["organizations"]
        }
        for row in (*params["roleSkills"], *params["projectSkills"]):
            row["skillId"] = skill_ids.get(row["skillId"], row["skillId"])
        for row in params["roleOrganizations"]:
            row["organizationId"] = organization_ids.get(
                row["organizationId"], row["organizationId"]
            )
        return reused, created

    async def _resolve_entity(
        self, tx: Any, label: str, id_key: str, row: dict[str, Any]
    ) -> ResolutionDecision:
        if label in {"Skill", "Certification"}:
            normalized = "normalizedName" if label == "Skill" else "normalizedComposite"
            record = await self._exact_domain_match(tx, label, id_key, normalized, row)
            if not record:
                return await self._fuzzy(tx, label, id_key, normalized, row[normalized])
            self._merge_row_aliases(row, record)
            return _exact_decision(record, "canonical_or_alias", record["name"])
        if label == "Organization":
            if row["website"]:
                exact = await tx.run(
                    "CYPHER 25 MATCH (n:Organization {lookupBucket:$bucket,normalizedName:$normalizedName,website:$website}) "
                    "RETURN n.organizationId AS entityId ORDER BY n.organizationId LIMIT 1",
                    bucket=row["lookupBucket"],
                    normalizedName=row["normalizedName"],
                    website=row["website"],
                )
                record = await exact.single(strict=False)
                if record:
                    return _exact_decision(
                        record, "exact_disambiguated", row["normalizedName"]
                    )
            return ResolutionDecision(None, "created_without_safe_alias", 0.0)

        if row.get("canonicalKey"):
            result = await tx.run(
                f"CYPHER 25 MATCH (n:{label} {{canonicalKey:$canonicalKey}}) RETURN n.{id_key} AS entityId LIMIT 1",
                canonicalKey=row["canonicalKey"],
            )
            record = await result.single(strict=False)
            if record:
                return _exact_decision(record, "alias_catalog", row["canonicalKey"])
        if label == "Language":
            if not row["isoCode"]:
                return await self._fuzzy(
                    tx, label, id_key, "normalizedName", row["normalizedName"]
                )
            result = await tx.run(
                "CYPHER 25 MATCH (n:Language {isoCode:$isoCode}) RETURN n.languageId AS entityId LIMIT 1",
                isoCode=row["isoCode"],
            )
            return _exact_decision(
                await result.single(strict=False), "exact_iso", row["isoCode"]
            )
        if not row["completeKey"]:
            return await self._fuzzy_location(tx, row)
        result = await tx.run(
            "CYPHER 25 MATCH (n:Location {completeKey:$key}) RETURN n.locationId AS entityId LIMIT 1",
            key=row["completeKey"],
        )
        return _exact_decision(
            await result.single(strict=False), "exact_composite", row["completeKey"]
        )

    async def _exact_domain_match(
        self,
        tx: Any,
        label: str,
        id_key: str,
        normalized_key: str,
        row: dict[str, Any],
    ) -> dict[str, Any] | None:
        result = await tx.run(
            f"CYPHER 25 MATCH (n:{label}) "
            f"WHERE n.canonicalKey = $canonicalKey OR n.{normalized_key} = $normalizedValue "
            "OR $normalizedObserved IN coalesce(n.normalizedAliases, []) "
            f"RETURN n.{id_key} AS entityId,n.canonicalKey AS canonicalKey,n.name AS name,"
            "coalesce(n.aliases,[]) AS aliases,coalesce(n.normalizedAliases,[]) AS normalizedAliases "
            "ORDER BY n.canonicalKey LIMIT 3",
            canonicalKey=row["canonicalKey"],
            normalizedValue=row[normalized_key],
            normalizedObserved=normalize_text(row["sourceValue"]),
        )
        records = await result.data()
        keys = {record["canonicalKey"] for record in records}
        if len(keys) > 1:
            raise IngestionError(
                ErrorCode.NEO4J_CONSTRAINT_CONFLICT,
                False,
                "alias maps to multiple canonical nodes",
            )
        return records[0] if records else None

    @staticmethod
    def _merge_row_aliases(row: dict[str, Any], record: dict[str, Any]) -> None:
        row["canonicalKey"] = record["canonicalKey"]
        row["name"] = record["name"]
        row["normalizedName"] = normalize_text(record["name"])
        aliases, normalized = normalized_aliases(
            record["name"], [*record["aliases"], *row["aliases"]]
        )
        row["aliases"], row["normalizedAliases"] = aliases, normalized

    async def _fuzzy_location(self, tx: Any, row: dict[str, Any]):
        result = await tx.run(
            "CYPHER 25 MATCH (n:Location {lookupBucket:$bucket}) "
            "RETURN n.locationId AS entityId,n.normalizedCity AS city,"
            "n.normalizedRegion AS region,n.normalizedCountryCode AS countryCode "
            "ORDER BY n.locationId LIMIT $limit",
            bucket=row["lookupBucket"],
            limit=self.settings.fuzzy_candidate_limit,
        )
        records = await result.data()
        fields = [
            key
            for key in ("city", "region", "countryCode")
            if row[f"normalized{key[0].upper()}{key[1:]}"]
        ]
        target = "|".join(
            row[f"normalized{key[0].upper()}{key[1:]}"] for key in fields
        )
        candidates = []
        for record in records:
            if any(not record.get(key) for key in fields):
                continue
            candidates.append(
                ResolutionCandidate(
                    str(record["entityId"]),
                    "|".join(str(record[key]) for key in fields),
                )
            )
        return choose_fuzzy(target, candidates, self.settings.fuzzy_threshold)

    async def _fuzzy(
        self, tx: Any, label: str, id_key: str, value_key: str, value: str
    ):
        query = _CANDIDATES % (label, id_key, value_key, value_key, id_key)
        result = await tx.run(
            query, bucket=value[:1] or "_", limit=self.settings.fuzzy_candidate_limit
        )
        records = await result.data()
        return choose_fuzzy(
            value,
            (
                ResolutionCandidate(
                    str(record["entityId"]), str(record["normalizedValue"])
                )
                for record in records
            ),
            self.settings.fuzzy_threshold,
        )

    def _base_parameters(
        self,
        profile: ParsedProfile,
        snapshot_id: UUID,
        projection_version: str,
    ) -> dict[str, Any]:
        candidate_roles = {item.role_ref: item for item in profile.candidate_roles}
        role_ids = {item.local_id: str(item.role_id) for item in profile.roles}
        org_ids = {
            item.local_id: str(item.organization_id) for item in profile.organizations
        }
        project_ids = {item.local_id: str(item.project_id) for item in profile.projects}
        skill_ids = {item.local_id: str(item.skill_id) for item in profile.skills}
        role_skill = {
            (item.role_ref, item.skill_ref): item for item in profile.role_skills
        }
        project_skill = {
            (item.project_ref, item.skill_ref): item for item in profile.project_skills
        }
        candidate_skill = {item.skill_ref: item for item in profile.candidate_skills}
        candidate_projects = {item.project_ref for item in profile.candidate_projects}
        language_rel = {item.language_ref: item for item in profile.candidate_languages}
        candidate_locations = {
            item.location_ref for item in profile.candidate_locations
        }
        cert_rel = {
            item.certification_ref: item for item in profile.candidate_certifications
        }
        params: dict[str, Any] = {
            "snapshotId": str(snapshot_id),
            "projectionVersion": projection_version,
            "normalizerVersion": NORMALIZER_VERSION,
            "fuzzyThreshold": self.settings.fuzzy_threshold,
            "candidate": {
                "candidateId": str(profile.candidate.candidate_id),
                "telegramId": profile.candidate.telegram_id,
                "fullName": profile.candidate.full_name,
                "email": profile.candidate.email,
                "phone": profile.candidate.phone,
                "headline": profile.candidate.headline,
                "summary": profile.candidate.summary,
            },
            "roles": [],
            "organizations": [],
            "roleOrganizations": [],
            "skills": [],
            "roleSkills": [],
            "projects": [],
            "projectSkills": [],
            "languages": [],
            "locations": [],
            "certifications": [],
        }
        for item in profile.roles:
            rel = candidate_roles.get(item.local_id)
            title_name, title_observed, title_key = self._canonical_observation(
                "role_title", item.canonical_name, item.observed_value or item.title
            )
            title_aliases, title_normalized_aliases = normalized_aliases(
                title_name, [title_observed]
            )
            employment_name = employment_key = None
            employment_aliases: list[str] = []
            employment_normalized_aliases: list[str] = []
            if item.employment_type:
                employment_name, employment_observed, employment_key = self._canonical_observation(
                    "employment_type", None, item.employment_type
                )
                employment_aliases, employment_normalized_aliases = normalized_aliases(
                    employment_name, [employment_observed]
                )
            params["roles"].append(
                {
                    "roleId": str(item.role_id),
                    "title": title_name,
                    "normalizedTitle": normalize_text(title_name),
                    "titleCanonicalKey": title_key,
                    "titleAliases": title_aliases,
                    "titleNormalizedAliases": title_normalized_aliases,
                    "description": item.description,
                    "employmentType": employment_name,
                    "employmentTypeCanonicalKey": employment_key,
                    "employmentTypeAliases": employment_aliases,
                    "employmentTypeNormalizedAliases": employment_normalized_aliases,
                    "embedding": item.embedding,
                    "embeddingModel": item.embedding_model,
                    "embeddingDimension": len(item.embedding)
                    if item.embedding
                    else None,
                    "from": rel.from_date if rel else None,
                    "to": rel.to_date if rel else None,
                    "isCurrent": rel.is_current if rel else False,
                    "candidateEvidence": rel is not None,
                }
            )
        for item in profile.organizations:
            normalized = normalize_text(item.name)
            industry_name = industry_key = None
            industry_aliases: list[str] = []
            industry_normalized_aliases: list[str] = []
            if item.industry:
                industry_name, industry_observed, industry_key = self._canonical_observation(
                    "industry", item.industry_canonical_name, item.industry_observed_value or item.industry
                )
                industry_aliases, industry_normalized_aliases = normalized_aliases(
                    industry_name, [industry_observed]
                )
            params["organizations"].append(
                {
                    "organizationId": str(item.organization_id),
                    "sourceEntityId": str(item.organization_id),
                    "name": item.name,
                    "normalizedName": normalized,
                    "lookupBucket": normalized[:1] or "_",
                    "entityType": item.entity_type,
                    "industry": industry_name,
                    "industryCanonicalKey": industry_key,
                    "industryAliases": industry_aliases,
                    "industryNormalizedAliases": industry_normalized_aliases,
                    "website": normalize_url(str(item.website))
                    if item.website
                    else None,
                }
            )
        for item in profile.role_organizations:
            tenure = candidate_roles.get(item.role_ref)
            params["roleOrganizations"].append(
                {
                    "roleId": role_ids[item.role_ref],
                    "organizationId": org_ids[item.organization_ref],
                    "from": tenure.from_date if tenure else None,
                    "to": tenure.to_date if tenure else None,
                }
            )
        for item in profile.skills:
            name, observed, key = self._canonical_observation(
                "skill", item.canonical_name, item.observed_value or item.name
            )
            normalized = normalize_text(name)
            aliases, normalized_alias_values = normalized_aliases(name, [observed])
            evidence = candidate_skill.get(item.local_id)
            proficiency = self.aliases.resolve("proficiency", evidence.proficiency) if evidence and evidence.proficiency else None
            params["skills"].append(
                {
                    "skillId": str(uuid5(NAMESPACE_URL, key)),
                    "sourceEntityId": str(item.skill_id),
                    "name": name,
                    "sourceValue": observed,
                    "canonicalKey": key,
                    "normalizedName": normalized,
                    "aliases": aliases,
                    "normalizedAliases": normalized_alias_values,
                    "lookupBucket": normalized[:1] or "_",
                    "category": item.category,
                    "candidateEvidence": {"proficiency": evidence.proficiency, "proficiencyCanonicalKey": proficiency.canonical_key if proficiency else None}
                    if evidence
                    else None,
                }
            )
        for (role_ref, skill_ref), item in role_skill.items():
            params["roleSkills"].append(
                {
                    "roleId": role_ids[role_ref],
                    "skillId": skill_ids[skill_ref],
                    "isPrimary": item.is_primary,
                }
            )
        for item in profile.projects:
            params["projects"].append(
                {
                    "projectId": str(item.project_id),
                    "name": item.name,
                    "projectType": item.project_type,
                    "description": item.description,
                    "startDate": item.start_date,
                    "endDate": item.end_date,
                    "embedding": item.embedding,
                    "embeddingModel": item.embedding_model,
                    "embeddingDimension": len(item.embedding)
                    if item.embedding
                    else None,
                    "candidateEvidence": item.local_id in candidate_projects,
                }
            )
        for (project_ref, skill_ref), item in project_skill.items():
            params["projectSkills"].append(
                {
                    "projectId": project_ids[project_ref],
                    "skillId": skill_ids[skill_ref],
                    "isPrimary": item.is_primary,
                }
            )
        for item in profile.languages:
            name, observed, key = self._canonical_observation(
                "language", item.canonical_name, item.observed_value or item.name
            )
            normalized = normalize_text(name)
            aliases, normalized_alias_values = normalized_aliases(name, [observed])
            rel = language_rel.get(item.local_id)
            proficiency = self.aliases.resolve("proficiency", rel.proficiency) if rel and rel.proficiency else None
            params["languages"].append(
                {
                    "languageId": str(uuid5(NAMESPACE_URL, key)),
                    "isoCode": normalize_iso(item.iso_code),
                    "name": name,
                    "sourceValue": observed,
                    "canonicalKey": key,
                    "normalizedName": normalized,
                    "aliases": aliases,
                    "normalizedAliases": normalized_alias_values,
                    "lookupBucket": normalized[:1] or "_",
                    "proficiency": rel.proficiency if rel else None,
                    "proficiencyCanonicalKey": proficiency.canonical_key if proficiency else None,
                    "isNative": rel.is_native if rel else None,
                    "candidateEvidence": rel is not None,
                }
            )
        for item in profile.locations:
            country_alias = self.aliases.resolve("country", item.country_code) if item.country_code else None
            context = {"countryCode": country_alias.canonical_display} if country_alias and country_alias.canonical_display else {}
            region_alias = self.aliases.resolve("region", item.region, context=context) if item.region else None
            if region_alias and region_alias.canonical_key:
                context["regionKey"] = region_alias.canonical_key
            city_alias = self.aliases.resolve("city", item.city, context=context) if item.city else None
            normalized_city = normalize_text(city_alias.canonical_display if city_alias and city_alias.canonical_display else item.city)
            normalized_region = normalize_text(region_alias.canonical_display if region_alias and region_alias.canonical_display else item.region)
            normalized_country = country_alias.canonical_display if country_alias and country_alias.canonical_display else normalize_iso(item.country_code) or ""
            normalized = "|".join((normalized_city, normalized_region, normalized_country))
            complete = (
                normalized if item.city and item.region and item.country_code else None
            )
            location_key = (
                city_alias.canonical_key
                if city_alias and city_alias.canonical_key
                else region_alias.canonical_key
                if region_alias and region_alias.canonical_key
                else country_alias.canonical_key
                if country_alias
                else None
            )
            params["locations"].append(
                {
                    "locationId": str(uuid5(NAMESPACE_URL, location_key)) if location_key else str(item.location_id),
                    "city": item.city,
                    "region": item.region,
                    "countryCode": normalize_iso(item.country_code),
                    "completeKey": complete,
                    "canonicalKey": location_key,
                    "cityCanonicalKey": city_alias.canonical_key if city_alias else None,
                    "regionCanonicalKey": region_alias.canonical_key if region_alias else None,
                    "countryCanonicalKey": country_alias.canonical_key if country_alias else None,
                    "sourceValue": "|".join(value or "" for value in (item.city, item.region, item.country_code)),
                    "normalizedComposite": normalized,
                    "normalizedCity": normalized_city,
                    "normalizedRegion": normalized_region,
                    "normalizedCountryCode": normalized_country,
                    "lookupBucket": next(
                        (part[:1] for part in normalized.split("|") if part), "_"
                    ),
                    "candidateEvidence": item.local_id in candidate_locations,
                }
            )
        for item in profile.certifications:
            canonical_name, observed, certification_key = self._canonical_observation(
                "certification", item.canonical_name, item.observed_value or item.name
            )
            issuer_alias = self.aliases.resolve("certification_issuer", item.issuer)
            canonical_issuer = issuer_alias.canonical_display or item.issuer
            normalized = composite(canonical_name, canonical_issuer)
            aliases, normalized_alias_values = normalized_aliases(canonical_name, [observed])
            rel = cert_rel.get(item.local_id)
            params["certifications"].append(
                {
                    "certificationId": str(uuid5(NAMESPACE_URL, certification_key)),
                    "name": canonical_name,
                    "issuer": canonical_issuer,
                    "sourceValue": observed,
                    "canonicalKey": certification_key,
                    "issuerCanonicalKey": issuer_alias.canonical_key,
                    "normalizedName": normalize_text(canonical_name),
                    "aliases": aliases,
                    "normalizedAliases": normalized_alias_values,
                    "normalizedComposite": normalized,
                    "lookupBucket": normalized[:1] or "_",
                    "credentialId": rel.credential_id if rel else None,
                    "issueDate": rel.issue_date if rel else None,
                    "expiryDate": rel.expiry_date if rel else None,
                    "credentialUrl": str(rel.credential_url)
                    if rel and rel.credential_url
                    else None,
                    "candidateEvidence": rel is not None,
                }
            )
        return params

    def _canonical_observation(
        self, domain: str, supplied_canonical: str | None, observed: str
    ) -> tuple[str, str, str]:
        canonical = supplied_canonical
        if not canonical:
            bootstrap = self.aliases.resolve(domain, observed)  # optional seed hint only
            canonical = bootstrap.canonical_display or observed
        return canonical, observed, canonical_key(domain, canonical)


__all__ = ["CandidateGraphProjector", "PROJECTION_QUERY", "ProjectionResult"]
