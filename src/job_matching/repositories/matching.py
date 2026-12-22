"""Bounded read-only Cypher operations for candidate matching."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, LiteralString, cast

from job_matching.core.config import Neo4jSettings

if TYPE_CHECKING:
    from job_matching.services.aliases import AliasDomain, AliasResolution

from job_matching.db import Neo4jConnector
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas.matching import PlanSignal, SemanticQuery
from job_matching.tracing import stage

_DOMAIN_LOOKUPS: Final[dict[str, tuple[str, str, str, str]]] = {
    "skill": ("Skill", "canonicalKey", "name", "normalizedAliases"),
    "language": ("Language", "canonicalKey", "name", "normalizedAliases"),
    "certification": ("Certification", "canonicalKey", "name", "normalizedAliases"),
    "role_title": ("Role", "titleCanonicalKey", "title", "titleNormalizedAliases"),
    "industry": (
        "Organization",
        "industryCanonicalKey",
        "industry",
        "industryNormalizedAliases",
    ),
    "certification_issuer": (
        "Certification",
        "issuerCanonicalKey",
        "issuer",
        "issuerNormalizedAliases",
    ),
    "country": (
        "Location",
        "countryCanonicalKey",
        "country",
        "countryNormalizedAliases",
    ),
    "city": ("Location", "cityCanonicalKey", "city", "normalizedAliases"),
}

ELIGIBLE_CANDIDATES_QUERY: Final = """CYPHER 25
MATCH (candidate:Candidate)
USING INDEX candidate:Candidate(candidateId)
WHERE candidate.candidateId IS NOT NULL
  AND all(key IN $countryKeys WHERE EXISTS {
    MATCH (candidate)-[:LOCATED_IN]->(location:Location)
    WHERE location.countryCanonicalKey = key
  })
  AND all(key IN $cityKeys WHERE EXISTS {
    MATCH (candidate)-[:LOCATED_IN]->(location:Location)
    WHERE location.cityCanonicalKey = key
  })
RETURN candidate.candidateId AS candidateId
ORDER BY candidateId
LIMIT $candidateSetLimit
"""

CANDIDATE_FACTS_QUERY: Final = """CYPHER 25
UNWIND $candidateIds AS requestedId
MATCH (candidate:Candidate {candidateId: requestedId})
RETURN candidate.candidateId AS candidateId,
  COLLECT { MATCH (candidate)-[rel:HAS_SKILL]->(skill:Skill)
            RETURN {key:skill.canonicalKey, normalized:skill.normalizedName,
                    proficiencyKey:rel.proficiencyCanonicalKey} AS item } AS skills,
  COLLECT { MATCH (candidate)-[rel:SPEAKS]->(language:Language)
            RETURN {key:language.canonicalKey, normalized:language.normalizedName,
                    proficiencyKey:rel.proficiencyCanonicalKey, native:rel.isNative} AS item } AS languages,
  COLLECT { MATCH (candidate)-[:LOCATED_IN]->(location:Location)
            RETURN {cityKey:location.cityCanonicalKey,
                    countryKey:location.countryCanonicalKey} AS item } AS locations,
  COLLECT { MATCH (candidate)-[:CERTIFIED_IN]->(certification:Certification)
            RETURN {key:certification.canonicalKey, issuerKey:certification.issuerCanonicalKey,
                    normalized:certification.normalizedComposite} AS item } AS certifications,
  COLLECT { MATCH (candidate)-[rel:HAS_EXPERIENCE_IN]->(role:Role)
            WITH role,collect(DISTINCT rel.engagementType) AS types,
                 sum(rel.tenureYears) AS tenure,count(rel.tenureYears) AS known
            RETURN {titleKey:role.titleCanonicalKey, normalizedTitle:role.normalizedTitle,
                    engagementTypes:types,tenureYears:CASE WHEN known>0 THEN tenure END} AS item } AS roles,
  COLLECT { MATCH (candidate)-[:HAS_EXPERIENCE_IN]->(:Role)-[:AT]->(org:Organization)
            RETURN {industryKey:org.industryCanonicalKey} AS item } AS industries
ORDER BY candidateId
"""

EXACT_ROLE_SEMANTIC_QUERY: Final = """CYPHER 25
UNWIND $candidateIds AS requestedId
MATCH (candidate:Candidate {candidateId: requestedId})-[:HAS_EXPERIENCE_IN]->(node:Role)
WHERE node.embeddingModel = $embeddingModel AND node.embeddingDimension = $embeddingDimensions
RETURN DISTINCT candidate.candidateId AS candidateId, node.roleId AS nodeId,
       vector.similarity.cosine(node.embedding, $queryEmbedding) AS score
ORDER BY candidateId, score DESC, nodeId
LIMIT $semanticResultLimit
"""

EXACT_PROJECT_SEMANTIC_QUERY: Final = """CYPHER 25
UNWIND $candidateIds AS requestedId
MATCH (candidate:Candidate {candidateId: requestedId})-[:HAS_EXPERIENCE_IN*0..1]->()-[:HAS_PROJECT]->(node:Project)
WHERE node.embeddingModel = $embeddingModel AND node.embeddingDimension = $embeddingDimensions
RETURN DISTINCT candidate.candidateId AS candidateId, node.projectId AS nodeId,
       vector.similarity.cosine(node.embedding, $queryEmbedding) AS score
ORDER BY candidateId, score DESC, nodeId
LIMIT $semanticResultLimit
"""

ANN_ROLE_SEMANTIC_QUERY: Final = """CYPHER 25
CALL db.index.vector.queryNodes('role_embedding_vector_idx', $annTopK, $queryEmbedding)
YIELD node, score AS annScore
MATCH (candidate:Candidate)-[:HAS_EXPERIENCE_IN]->(node)
WHERE candidate.candidateId IN $candidateIds
  AND node.embeddingModel = $embeddingModel AND node.embeddingDimension = $embeddingDimensions
WITH candidate, node, vector.similarity.cosine(node.embedding, $queryEmbedding) AS score
RETURN DISTINCT candidate.candidateId AS candidateId, node.roleId AS nodeId, score
ORDER BY score DESC, candidateId, nodeId
LIMIT $semanticResultLimit
"""

ANN_PROJECT_SEMANTIC_QUERY: Final = """CYPHER 25
CALL db.index.vector.queryNodes('project_embedding_vector_idx', $annTopK, $queryEmbedding)
YIELD node, score AS annScore
MATCH (candidate:Candidate)-[:HAS_EXPERIENCE_IN*0..1]->()-[:HAS_PROJECT]->(node)
WHERE candidate.candidateId IN $candidateIds
  AND node.embeddingModel = $embeddingModel AND node.embeddingDimension = $embeddingDimensions
WITH candidate, node, vector.similarity.cosine(node.embedding, $queryEmbedding) AS score
RETURN DISTINCT candidate.candidateId AS candidateId, node.projectId AS nodeId, score
ORDER BY score DESC, candidateId, nodeId
LIMIT $semanticResultLimit
"""


@dataclass(frozen=True, slots=True)
class CandidateFacts:
    candidate_id: str
    skills: list[dict[str, Any]]
    languages: list[dict[str, Any]]
    locations: list[dict[str, Any]]
    certifications: list[dict[str, Any]]
    roles: list[dict[str, Any]]
    industries: list[dict[str, Any]]


class CandidateMatchRepository:
    def __init__(
        self,
        connector: Neo4jConnector,
        *,
        candidate_set_limit: int,
        settings: Neo4jSettings | None = None,
    ) -> None:
        self.settings = settings or Neo4jSettings()
        self.connector = connector
        self.candidate_set_limit = candidate_set_limit

    async def resolve_alias(
        self,
        domain: AliasDomain,
        observed_value: str,
        canonical_name: str | None = None,
    ) -> AliasResolution:
        """Resolve a JD value against canonical names and aliases stored in Neo4j."""

        from job_matching.services.aliases import AliasResolution, ResolutionMethod
        from job_matching.services.normalization import (
            levenshtein_similarity,
            normalize_text,
        )

        definition = _DOMAIN_LOOKUPS.get(domain)
        if domain == "employment_type":
            from job_matching.services.aliases import get_default_alias_resolver

            return (
                get_default_alias_resolver()
                .resolve("employment_type", observed_value)
                .model_copy(
                    update={"normalizer_version": self.settings.normalizer_version}
                )
            )
        if definition is None:
            return AliasResolution(
                domain=domain,
                original_value=observed_value,
                normalized_value=normalize_text(observed_value),
                status="unresolved",
                method="unresolved",
                confidence=0,
                catalog_version="neo4j-domain-aliases-v1",
                normalizer_version=self.settings.normalizer_version,
            )
        label, key_property, name_property, aliases_property = definition
        with stage("neo4j.alias_lookup", kind="retriever") as lookup:
            lookup.input(
                {
                    "type": domain,
                    "observed": observed_value,
                    "canonical": canonical_name,
                }
            )
            result = await self.connector.execute_read(
                cast(
                    LiteralString,
                    f"CYPHER 25 MATCH (n:{label}) WHERE n.{key_property} IS NOT NULL "
                    f"RETURN DISTINCT n.{key_property} AS canonicalKey,n.{name_property} AS name,"
                    f"coalesce(n.{aliases_property},[]) AS normalizedAliases "
                    "ORDER BY canonicalKey LIMIT 10000",
                )
            )
            lookup.counts(candidates=len(result.records))
        normalized_observed = normalize_text(observed_value)
        normalized_canonical = (
            normalize_text(canonical_name) if canonical_name else None
        )
        candidates: dict[str, tuple[str, float, str]] = {}
        for record in result.records:
            key, name = str(record["canonicalKey"]), str(record["name"])
            values = {
                normalize_text(name),
                *(str(v) for v in record["normalizedAliases"]),
            }
            exact = normalized_observed in values or (
                normalized_canonical is not None
                and normalized_canonical == normalize_text(name)
            )
            score = (
                1.0
                if exact
                else max(
                    (
                        levenshtein_similarity(normalized_observed, value)
                        for value in values
                    ),
                    default=0,
                )
            )
            method = (
                "alias"
                if normalized_observed in set(record["normalizedAliases"])
                else "canonical"
            )
            if not exact:
                method = "levenshtein"
            candidates[key] = (name, score, method)
        threshold = self.settings.levenshtein_threshold
        best_score = max((item[1] for item in candidates.values()), default=0)
        best = {
            key: value
            for key, value in candidates.items()
            if value[1] == best_score and best_score >= threshold
        }
        status = (
            "resolved"
            if len(best) == 1
            else "ambiguous"
            if len(best) > 1
            else "unresolved"
        )
        selected_key = next(iter(best)) if len(best) == 1 else None
        selected = best.get(selected_key) if selected_key else None
        return AliasResolution(
            domain=domain,
            original_value=observed_value,
            normalized_value=normalized_observed,
            status=status,
            method=cast(ResolutionMethod, selected[2] if selected else status),
            confidence=best_score,
            canonical_key=selected_key,
            canonical_display=selected[0] if selected else None,
            candidates=sorted(best),
            catalog_version="neo4j-domain-aliases-v1",
            normalizer_version=self.settings.normalizer_version,
        )

    async def eligible_candidate_ids(self, hard: list[PlanSignal]) -> list[str]:
        countries: list[str] = []
        cities: list[str] = []
        for signal in hard:
            components = signal.canonical_components
            if signal.requirement_type == "country" and signal.canonical_key:
                countries.append(signal.canonical_key)
            elif signal.requirement_type == "city" and signal.canonical_key:
                cities.append(signal.canonical_key)
            elif components:
                if components.country_key:
                    countries.append(components.country_key)
                if components.city_key:
                    cities.append(components.city_key)
        result = await self.connector.execute_read(
            ELIGIBLE_CANDIDATES_QUERY,
            {
                "countryKeys": sorted(set(countries)),
                "cityKeys": sorted(set(cities)),
                "candidateSetLimit": self.candidate_set_limit + 1,
            },
        )
        candidate_ids = [str(record["candidateId"]) for record in result.records]
        if len(candidate_ids) > self.candidate_set_limit:
            raise IngestionError(ErrorCode.SEARCH_CAPACITY_EXCEEDED, True)
        return candidate_ids

    async def ensure_vector_indexes(self, dimensions: int) -> None:
        result = await self.connector.execute_read(
            "CYPHER 25 SHOW VECTOR INDEXES YIELD name,state,options "
            "WHERE name IN ['role_embedding_vector_idx','project_embedding_vector_idx'] "
            "RETURN name,state,options ORDER BY name LIMIT 2"
        )
        expected = {"role_embedding_vector_idx", "project_embedding_vector_idx"}
        found: set[str] = set()
        for record in result.records:
            found.add(str(record["name"]))
            config = dict(dict(record["options"] or {}).get("indexConfig") or {})
            if (
                str(record["state"]) != "ONLINE"
                or config.get("vector.dimensions") != dimensions
                or str(config.get("vector.similarity_function", "")).lower() != "cosine"
            ):
                raise IngestionError(ErrorCode.VECTOR_INDEX_INCOMPATIBLE, True)
        if found != expected:
            raise IngestionError(ErrorCode.VECTOR_INDEX_INCOMPATIBLE, True)

    async def explain(
        self, embedding: list[float], *, embedding_model: str
    ) -> dict[str, set[str]]:
        """Compile every search query and reject global scans or Cartesian products."""

        common = {
            "candidateIds": [],
            "queryEmbedding": embedding,
            "embeddingModel": embedding_model,
            "embeddingDimensions": len(embedding),
            "annTopK": 10,
            "semanticResultLimit": 100,
        }
        definitions = {
            "eligible": (
                ELIGIBLE_CANDIDATES_QUERY,
                {"countryKeys": [], "cityKeys": [], "candidateSetLimit": 10},
            ),
            "facts": (CANDIDATE_FACTS_QUERY, {"candidateIds": []}),
            "exact_role": (EXACT_ROLE_SEMANTIC_QUERY, common),
            "exact_project": (EXACT_PROJECT_SEMANTIC_QUERY, common),
            "ann_role": (ANN_ROLE_SEMANTIC_QUERY, common),
            "ann_project": (ANN_PROJECT_SEMANTIC_QUERY, common),
        }
        plans: dict[str, set[str]] = {}
        for name, (statement, parameters) in definitions.items():
            explained = statement.replace("CYPHER 25\n", "CYPHER 25 EXPLAIN\n", 1)
            result = await self.connector.execute_read(
                cast(LiteralString, explained), parameters
            )
            operators = self._operators(result.summary.plan)
            prohibited = {"AllNodesScan", "CartesianProduct"} & operators
            if prohibited:
                raise RuntimeError(
                    f"search plan {name} contains prohibited operators: {sorted(prohibited)}"
                )
            plans[name] = operators
        return plans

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
        values = {str(operator).split("@", 1)[0]}
        for child in children:
            values.update(cls._operators(child))
        return values

    async def candidate_facts(self, candidate_ids: list[str]) -> list[CandidateFacts]:
        if not candidate_ids:
            return []
        result = await self.connector.execute_read(
            CANDIDATE_FACTS_QUERY, {"candidateIds": candidate_ids}
        )
        return [
            CandidateFacts(
                candidate_id=str(record["candidateId"]),
                skills=list(record["skills"]),
                languages=list(record["languages"]),
                locations=list(record["locations"]),
                certifications=list(record["certifications"]),
                roles=list(record["roles"]),
                industries=list(record["industries"]),
            )
            for record in result.records
        ]

    async def semantic_scores(
        self,
        query: SemanticQuery,
        embedding: list[float],
        candidate_ids: list[str],
        *,
        embedding_model: str,
        embedding_dimensions: int,
        exact: bool,
        ann_top_k: int,
        result_limit: int,
    ) -> dict[str, float]:
        if query.target == "role":
            statement = EXACT_ROLE_SEMANTIC_QUERY if exact else ANN_ROLE_SEMANTIC_QUERY
        else:
            statement = (
                EXACT_PROJECT_SEMANTIC_QUERY if exact else ANN_PROJECT_SEMANTIC_QUERY
            )
        result = await self.connector.execute_read(
            statement,
            {
                "candidateIds": candidate_ids,
                "queryEmbedding": embedding,
                "embeddingModel": embedding_model,
                "embeddingDimensions": embedding_dimensions,
                "annTopK": ann_top_k,
                "semanticResultLimit": result_limit,
            },
        )
        best: dict[str, float] = {}
        for record in result.records:
            candidate_id = str(record["candidateId"])
            score = max(0.0, min(1.0, float(record["score"] or 0)))
            best[candidate_id] = max(best.get(candidate_id, 0), score)
        return best


__all__ = [
    "ANN_PROJECT_SEMANTIC_QUERY",
    "ANN_ROLE_SEMANTIC_QUERY",
    "CANDIDATE_FACTS_QUERY",
    "ELIGIBLE_CANDIDATES_QUERY",
    "CandidateFacts",
    "CandidateMatchRepository",
]
