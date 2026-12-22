"""Atomic Cypher 25 projection. All identifiers in query templates are application constants."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, LiteralString, cast
from uuid import UUID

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
from job_matching.services.aliases import AliasResolver, get_default_alias_resolver
from job_matching.services.experience import (
    READ_PROJECTS,
    READ_ROLES,
    ProjectionContext,
    resolve_projects,
    resolve_roles,
)
from job_matching.services.graph_resolution import (
    Node,
    Pages,
    SharedResolution,
    key_for,
)
from job_matching.tracing import register_name, set_trace, stage

_SHARED = {
    "Organization": "organizations",
    "Skill": "skills",
    "Language": "languages",
    "Location": "locations",
    "Certification": "certifications",
}


def _lookup(label: str) -> str:
    return f"""CYPHER 25
MATCH (n:{label}) USING INDEX n:{label}(canonicalKey)
WHERE n.canonicalKey > $after
RETURN n{{.{label.lower()}Id,.name,.canonicalKey,.aliases,.issuer,.country,.city}} AS node
ORDER BY n.canonicalKey LIMIT $limit"""


def _candidate_pages(tx: Any, label: str, limit: int, writes: dict[str, Node]) -> Pages:
    """Keyset pagination keeps the global best eligible even beyond the first page."""
    key = label.lower() + "Id"
    first = None

    async def pages():
        nonlocal first
        after = ""
        while True:
            if after or first is None:
                result = await tx.run(_lookup(label), after=after, limit=limit)
                rows = [record["node"] async for record in result]
                if not after:
                    first = rows
            else:
                rows = first
            yield {row[key]: row for row in rows if row[key] not in writes}
            if len(rows) < limit:
                break
            after = rows[-1]["canonicalKey"]
        yield {k: v["props"] for k, v in writes.items()}

    return pages


def _shared_write(label: str, collection: str) -> str:
    key = label.lower() + "Id"
    # CREATE deliberately lets a concurrent insert fail the uniqueness check.
    # Alias updates take the node lock before reading the existing array.
    return f"""
CALL () {{
  UNWIND ${collection} AS row
  FOREACH (_ IN CASE WHEN row.create THEN [1] ELSE [] END |
    CREATE (fresh:{label}) SET fresh = row.props)
  WITH row
  MATCH (n:{label} {{{key}: row.props.{key}}})
  SET n.lastSnapshotId=$snapshotId, n.normalizerVersion=$normalizerVersion,
      n.resolutionMethod=row.props.resolutionMethod,n.resolutionScore=row.props.resolutionScore,
      n.resolutionThreshold=row.props.resolutionThreshold
  WITH n,row,[i IN range(0,size(row.props.normalizedAliases)-1)
      WHERE NOT row.props.normalizedAliases[i] IN coalesce(n.normalizedAliases,[])] AS added
  SET n.aliases=coalesce(n.aliases,[])+[i IN added | row.props.aliases[i]],
      n.normalizedAliases=coalesce(n.normalizedAliases,[])+[i IN added | row.props.normalizedAliases[i]]
  RETURN count(*) AS {collection}Processed
}}"""


PROJECTION_QUERY = (
    """CYPHER 25
MERGE (candidate:Candidate {telegramId: $candidate.telegramId})
ON CREATE SET candidate.candidateId = $candidate.candidateId
SET candidate += $candidate, candidate.lastSnapshotId=$snapshotId,
    candidate.lastProjectionVersion=$projectionVersion, candidate.normalizerVersion=$normalizerVersion,
    candidate.projectedSnapshots=coalesce(candidate.projectedSnapshots,[])+$snapshotId
WITH candidate
"""
    + "".join(_shared_write(label, collection) for label, collection in _SHARED.items())
    + """
CALL (candidate) {
  UNWIND $candidateSkills AS row
  MATCH (n:Skill {skillId:row.id})
  MERGE (candidate)-[r:HAS_SKILL]->(n)
  SET r.evidence=CASE WHEN r.evidence='stated' THEN 'stated' ELSE row.evidence END,
      r.proficiency=row.proficiency,r.proficiencyCanonicalKey=row.proficiencyKey,r.lastSnapshotId=$snapshotId
}
CALL (candidate) {
  UNWIND $candidateLanguages AS row
  MATCH (n:Language {languageId:row.id})
  MERGE (candidate)-[r:SPEAKS]->(n)
  SET r.proficiency=row.proficiency,r.proficiencyCanonicalKey=row.proficiencyKey,r.isNative=row.native,r.lastSnapshotId=$snapshotId
}
CALL (candidate) {
  UNWIND $candidateLocations AS row
  MATCH (n:Location {locationId:row.id})
  MERGE (candidate)-[r:LOCATED_IN]->(n)
  SET r.lastSnapshotId=$snapshotId
}
CALL (candidate) {
  UNWIND $candidateCertifications AS row
  MATCH (n:Certification {certificationId:row.id})
  MERGE (candidate)-[r:CERTIFIED_IN]->(n)
  SET r.credentialId=row.credentialId,r.issueDate=row.issueDate,r.expiryDate=row.expiryDate,r.credentialUrl=row.credentialUrl,r.lastSnapshotId=$snapshotId
}
CALL () {
  UNWIND $roles AS row
  MERGE (role:Role {roleId:row.roleId})
  ON CREATE SET role.title=row.title,role.titleCanonicalKey=row.titleCanonicalKey,role.normalizedTitle=row.normalizedTitle
  SET role += row.props,role.lastSnapshotId=$snapshotId,role.normalizerVersion=$normalizerVersion,role.lastProjectionVersion=$projectionVersion
  WITH role,row
  OPTIONAL MATCH (org:Organization {organizationId:row.organizationId})
  FOREACH (_ IN CASE WHEN org IS NULL THEN [] ELSE [1] END | MERGE (role)-[:AT]->(org))
  RETURN count(*) AS rolesProcessed
}
CALL (candidate) {
  UNWIND $periods AS row
  MATCH (role:Role {roleId:row.roleId})
  CALL (candidate,role,row) {
    WHEN row.edge IS NOT NULL THEN {
      MATCH (candidate)-[p:HAS_EXPERIENCE_IN]->(role) WHERE elementId(p)=row.edge RETURN p
    }
    WHEN row.props.from IS NULL THEN {
      CREATE (candidate)-[p:HAS_EXPERIENCE_IN]->(role) RETURN p
    }
    ELSE {
      MERGE (candidate)-[p:HAS_EXPERIENCE_IN {from:row.props.from}]->(role) RETURN p
    }
  }
  SET p += row.props,p.lastSnapshotId=$snapshotId,
      p.tenureYears=CASE WHEN row.props.from IS NULL THEN null ELSE toFloat(duration.between(row.props.from,coalesce(row.props.to,date())).months)/12.0 END
}
CALL () {
  UNWIND $roleSkills AS row
  MATCH (r:Role {roleId:row.roleId})
  CALL (row) { MATCH (s:Skill {skillId:row.skillId}) RETURN s LIMIT 1 }
  MERGE (r)-[e:USED_SKILL]->(s) SET e.isPrimary=row.primary,e.lastSnapshotId=$snapshotId
}
CALL () {
  UNWIND $projects AS row
  MERGE (p:Project {projectId:row.projectId})
  SET p += row.props,p.lastSnapshotId=$snapshotId,p.normalizerVersion=$normalizerVersion,p.lastProjectionVersion=$projectionVersion
  RETURN count(*) AS projectsProcessed
}
CALL (candidate) {
  UNWIND $candidateProjects AS id
  MATCH (p:Project {projectId:id})
  MERGE (candidate)-[:HAS_PROJECT]->(p)
}
CALL () {
  UNWIND $roleProjects AS row
  MATCH (r:Role {roleId:row.roleId})
  CALL (row) { MATCH (p:Project {projectId:row.projectId}) RETURN p LIMIT 1 }
  MERGE (r)-[:HAS_PROJECT]->(p)
}
CALL () {
  UNWIND $projectSkills AS row
  MATCH (p:Project {projectId:row.projectId})
  CALL (row) { MATCH (s:Skill {skillId:row.skillId}) RETURN s LIMIT 1 }
  MERGE (p)-[e:USED_SKILL]->(s) SET e.isPrimary=row.primary,e.lastSnapshotId=$snapshotId
}
RETURN projectsProcessed,rolesProcessed,organizationsProcessed,skillsProcessed,languagesProcessed,locationsProcessed,certificationsProcessed
"""
)


@dataclass(frozen=True, slots=True)
class ProjectionResult:
    counts: dict[str, int]
    fuzzy_reused: int
    fuzzy_created: int


def _parameters(
    profile: ParsedProfile, snapshot_id: UUID, version: str, normalizer: str
) -> Node:
    c = profile.candidate
    return {
        "candidate": {
            "candidateId": str(c.candidate_id),
            "telegramId": c.telegram_id,
            "fullName": c.full_name,
            "email": c.email,
            "phone": c.phone,
            "headline": c.headline,
            "summary": c.summary,
        },
        "snapshotId": str(snapshot_id),
        "projectionVersion": version,
        "normalizerVersion": normalizer,
        **{
            key: []
            for key in (
                *_SHARED.values(),
                "projects",
                "candidateProjects",
                "roleProjects",
                "projectSkills",
                "roles",
                "periods",
                "obsolete",
                "roleSkills",
                "candidateSkills",
                "candidateLanguages",
                "candidateLocations",
                "candidateCertifications",
            )
        },
    }


def _proficiency(value: str | None) -> str | None:
    return key_for("proficiency", value) if value else None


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

        @unit_of_work(
            timeout=self.settings.query_timeout_seconds,
            metadata={"application": "candidate-graph-projector"},
        )
        async def transaction(tx: Any) -> ProjectionResult:
            conflict = await tx.run(
                # Lock before reading snapshot history or allocating candidate-owned IDs.
                """CYPHER 25
                MERGE (c:Candidate {telegramId:$telegramId})
                ON CREATE SET c.candidateId=$candidateId
                SET c.candidateId=c.candidateId
                RETURN c.candidateId AS candidateId,
                       $snapshot IN coalesce(c.projectedSnapshots,[]) AS projected""",
                candidateId=str(profile.candidate.candidate_id),
                snapshot=str(snapshot_id),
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
            if record is not None and record["projected"]:
                return ProjectionResult({}, 0, 0)
            params = _parameters(
                profile,
                snapshot_id,
                projection_version,
                self.settings.normalizer_version,
            )
            fuzzy_reused, fuzzy_created = await self._resolve(tx, profile, params)
            with stage("neo4j.merge") as merge:
                merge.counts(created=fuzzy_created, reused=fuzzy_reused)
                merge.input(params)
                if params["obsolete"]:
                    # A bridging period can consolidate several earlier edges.
                    await tx.run(
                        "CYPHER 25 MATCH ()-[p:HAS_EXPERIENCE_IN]->() WHERE elementId(p) IN $edges DELETE p",
                        edges=params["obsolete"],
                    )
                result = await tx.run(PROJECTION_QUERY, params)
                scalar = await result.single()
                counts = {key: int(scalar[key]) for key in scalar.keys()}
                merge.output(counts)
                return ProjectionResult(counts, fuzzy_reused, fuzzy_created)

        try:
            with stage("neo4j.project", kind="chain") as projection:
                async with self.connector.session(access_mode="WRITE") as session:
                    set_trace(
                        projection_version=projection_version,
                        normalizer_version=self.settings.normalizer_version,
                        alias_catalog_version=self.aliases.catalog.catalog_version,
                    )
                    register_name(profile.candidate.full_name)
                    projection.input(profile)
                    try:
                        projected = await session.execute_write(transaction)
                    except ConstraintError:
                        projection.outcome("error", "NEO4J_CONSTRAINT_CONFLICT")
                        raise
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

        parameters = _parameters(
            profile, snapshot_id, projection_version, self.settings.normalizer_version
        )
        parameters["owner"] = str(profile.candidate.candidate_id)
        parameters.update(after="", limit=self.settings.fuzzy_candidate_limit)
        operators = set()
        for query in (
            PROJECTION_QUERY,
            READ_ROLES,
            READ_PROJECTS,
            *map(_lookup, _SHARED),
        ):
            explained = query.replace("CYPHER 25", "CYPHER 25 EXPLAIN", 1)
            result = await self.connector.execute_read(
                cast(LiteralString, explained), parameters
            )
            operators.update(self._operators(result.summary.plan))
        prohibited = {"AllNodesScan", "CartesianProduct"} & {
            op.split("@")[0] for op in operators
        }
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

    async def _resolve(
        self, tx: Any, profile: ParsedProfile, params: Node
    ) -> tuple[int, int]:
        shared = SharedResolution(self.aliases, self.settings.levenshtein_threshold)
        refs: dict[str, dict[str, str]] = {}
        created = reused = 0
        for label, collection in _SHARED.items():
            refs[label] = {}
            items = getattr(profile, collection)
            if not items:
                continue
            key = label.lower() + "Id"
            writes: dict[str, Node] = {}
            pages = _candidate_pages(
                tx, label, self.settings.fuzzy_candidate_limit, writes
            )
            for item in items:
                node, new = await shared.resolve(item, pages)
                node_id = node[key]
                refs[label][item.local_id] = node_id
                writes.setdefault(node_id, {"props": node, "create": new})
                created += int(new)
                reused += int(not new)
            params[collection] = [writes[k] for k in sorted(writes)]
        params["candidateSkills"] = [
            {
                "id": refs["Skill"][r.skill_ref],
                "evidence": r.evidence,
                "proficiency": r.proficiency,
                "proficiencyKey": _proficiency(r.proficiency),
            }
            for r in profile.candidate_skills
        ]
        params["candidateLanguages"] = [
            {
                "id": refs["Language"][r.language_ref],
                "proficiency": r.proficiency,
                "proficiencyKey": _proficiency(r.proficiency),
                "native": r.is_native,
            }
            for r in profile.candidate_languages
        ]
        params["candidateLocations"] = [
            {"id": refs["Location"][r.location_ref]}
            for r in profile.candidate_locations
        ]
        params["candidateCertifications"] = [
            {
                "id": refs["Certification"][r.certification_ref],
                "credentialId": r.credential_id,
                "credentialUrl": str(r.credential_url) if r.credential_url else None,
                "issueDate": r.issue_date,
                "expiryDate": r.expiry_date,
            }
            for r in profile.candidate_certifications
        ]
        context = ProjectionContext(tx, profile, refs, params)
        await resolve_roles(context, self.aliases, self.settings.levenshtein_threshold)
        await resolve_projects(context, self.settings.project_cosine_threshold)
        return reused, created
