"""Repeatable Cypher 25 candidate-profile schema and readiness checks."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Final, LiteralString, cast

from job_matching.db.neo4j import Neo4jConnector

SCHEMA_VERSION: Final = "candidate-profile-v2"

CONSTRAINTS: Final[tuple[str, ...]] = (
    "CYPHER 25 CREATE CONSTRAINT candidate_telegram_id_unique IF NOT EXISTS FOR (n:Candidate) REQUIRE n.telegramId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT candidate_candidate_id_unique IF NOT EXISTS FOR (n:Candidate) REQUIRE n.candidateId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT role_role_id_unique IF NOT EXISTS FOR (n:Role) REQUIRE n.roleId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT project_project_id_unique IF NOT EXISTS FOR (n:Project) REQUIRE n.projectId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT organization_id_unique IF NOT EXISTS FOR (n:Organization) REQUIRE n.organizationId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT skill_id_unique IF NOT EXISTS FOR (n:Skill) REQUIRE n.skillId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT language_id_unique IF NOT EXISTS FOR (n:Language) REQUIRE n.languageId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT language_iso_code_unique IF NOT EXISTS FOR (n:Language) REQUIRE n.isoCode IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT location_id_unique IF NOT EXISTS FOR (n:Location) REQUIRE n.locationId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT location_complete_key_unique IF NOT EXISTS FOR (n:Location) REQUIRE n.completeKey IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT certification_id_unique IF NOT EXISTS FOR (n:Certification) REQUIRE n.certificationId IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT organization_canonical_key_unique IF NOT EXISTS FOR (n:Organization) REQUIRE n.canonicalKey IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT skill_canonical_key_unique IF NOT EXISTS FOR (n:Skill) REQUIRE n.canonicalKey IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT language_canonical_key_unique IF NOT EXISTS FOR (n:Language) REQUIRE n.canonicalKey IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT certification_canonical_key_unique IF NOT EXISTS FOR (n:Certification) REQUIRE n.canonicalKey IS UNIQUE",
    "CYPHER 25 CREATE CONSTRAINT location_canonical_key_unique IF NOT EXISTS FOR (n:Location) REQUIRE n.canonicalKey IS UNIQUE",
)

INDEXES: Final[tuple[str, ...]] = (
    "CYPHER 25 CREATE INDEX skill_lookup_idx IF NOT EXISTS FOR (n:Skill) ON (n.lookupBucket, n.normalizedName)",
    "CYPHER 25 CREATE INDEX organization_lookup_idx IF NOT EXISTS FOR (n:Organization) ON (n.lookupBucket, n.normalizedName)",
    "CYPHER 25 CREATE INDEX certification_lookup_idx IF NOT EXISTS FOR (n:Certification) ON (n.lookupBucket, n.normalizedComposite)",
    "CYPHER 25 CREATE INDEX language_lookup_idx IF NOT EXISTS FOR (n:Language) ON (n.lookupBucket, n.normalizedName)",
    "CYPHER 25 CREATE INDEX location_lookup_idx IF NOT EXISTS FOR (n:Location) ON (n.lookupBucket, n.normalizedComposite)",
    "CYPHER 25 CREATE INDEX role_owner_idx IF NOT EXISTS FOR (n:Role) ON (n.candidateId)",
    "CYPHER 25 CREATE INDEX project_owner_idx IF NOT EXISTS FOR (n:Project) ON (n.candidateId)",
    "CYPHER 25 CREATE INDEX role_title_lookup_idx IF NOT EXISTS FOR (n:Role) ON (n.titleCanonicalKey, n.normalizedTitle)",
    "CYPHER 25 CREATE INDEX organization_industry_lookup_idx IF NOT EXISTS FOR (n:Organization) ON (n.industryCanonicalKey)",
)

VECTOR_INDEX_NAMES: Final[tuple[str, str]] = (
    "role_embedding_vector_idx",
    "project_embedding_vector_idx",
)


def vector_indexes(dimensions: int) -> tuple[str, str]:
    if not 1 <= dimensions <= 4096:
        raise ValueError("embedding dimensions must be between 1 and 4096")
    return (
        "CYPHER 25 CREATE VECTOR INDEX role_embedding_vector_idx IF NOT EXISTS "
        "FOR (n:Role) ON (n.embedding) OPTIONS {indexConfig: {"
        f"`vector.dimensions`: {dimensions}, "
        "`vector.similarity_function`: 'cosine'}}",
        "CYPHER 25 CREATE VECTOR INDEX project_embedding_vector_idx IF NOT EXISTS "
        "FOR (n:Project) ON (n.embedding) OPTIONS {indexConfig: {"
        f"`vector.dimensions`: {dimensions}, "
        "`vector.similarity_function`: 'cosine'}}",
    )


REQUIRED_SCHEMA_NAMES: Final[frozenset[str]] = frozenset(
    statement.split()[4] for statement in (*CONSTRAINTS, *INDEXES)
)


@dataclass(frozen=True, slots=True)
class SchemaInspection:
    server_version: str
    constraints: frozenset[str]
    indexes: dict[str, str]
    vector_indexes: dict[str, dict[str, Any]]
    apoc_available: bool


class CandidateGraphSchema:
    def __init__(
        self, connector: Neo4jConnector, embedding_dimensions: int = 1536
    ) -> None:
        self.connector = connector
        self.embedding_dimensions = embedding_dimensions
        self.vector_statements = vector_indexes(embedding_dimensions)
        self.required_names = REQUIRED_SCHEMA_NAMES | frozenset(VECTOR_INDEX_NAMES)

    async def inspect(self) -> SchemaInspection:
        version_result = await self.connector.execute_read(
            "CYPHER 25 CALL dbms.components() YIELD versions RETURN versions[0] AS version LIMIT 1"
        )
        constraint_result = await self.connector.execute_read(
            "CYPHER 25 SHOW CONSTRAINTS YIELD name RETURN name LIMIT 100"
        )
        index_result = await self.connector.execute_read(
            "CYPHER 25 SHOW INDEXES YIELD name,state,type,labelsOrTypes,properties,options RETURN name,state,type,labelsOrTypes,properties,options LIMIT 100"
        )
        procedure_result = await self.connector.execute_read(
            "CYPHER 25 SHOW PROCEDURES YIELD name WHERE name STARTS WITH 'apoc.' RETURN count(*) AS count"
        )
        vector_config: dict[str, dict[str, Any]] = {}
        for record in index_result.records:
            if str(record["type"]).upper() != "VECTOR":
                continue
            options = dict(record["options"] or {})
            config = dict(options.get("indexConfig") or {})
            vector_config[str(record["name"])] = {
                "dimensions": config.get("vector.dimensions"),
                "similarity": config.get("vector.similarity_function"),
                "labelsOrTypes": list(record["labelsOrTypes"] or []),
                "properties": list(record["properties"] or []),
            }
        return SchemaInspection(
            server_version=str(version_result.records[0]["version"]),
            constraints=frozenset(
                str(record["name"]) for record in constraint_result.records
            ),
            indexes={
                str(record["name"]): str(record["state"])
                for record in index_result.records
            },
            vector_indexes=vector_config,
            apoc_available=bool(procedure_result.records[0]["count"]),
        )

    async def apply(self) -> SchemaInspection:
        before = await self.inspect()
        major = int(before.server_version.split(".", 1)[0])
        if major < 2025:
            raise RuntimeError("Neo4j 2025.01 or newer is required for Cypher 25")
        self.validate_vector_indexes(before)
        for statement in (*CONSTRAINTS, *INDEXES, *self.vector_statements):
            await self.connector.execute_write(cast(LiteralString, statement))
        deadline = (
            asyncio.get_running_loop().time()
            + self.connector.settings.startup_timeout_seconds
        )
        while True:
            inspection = await self.inspect()
            self.validate_vector_indexes(inspection)
            if self.is_ready(inspection):
                return inspection
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("candidate graph indexes did not become ONLINE")
            await asyncio.sleep(0.2)

    def validate_vector_indexes(self, inspection: SchemaInspection) -> None:
        expected = {
            "role_embedding_vector_idx": "Role",
            "project_embedding_vector_idx": "Project",
        }
        for name, label in expected.items():
            config = inspection.vector_indexes.get(name)
            if config is None:
                continue
            if config.get("dimensions") != self.embedding_dimensions:
                raise RuntimeError(
                    f"Neo4j vector index {name} dimension is incompatible with configured embeddings"
                )
            if str(config.get("similarity", "")).lower() != "cosine":
                raise RuntimeError(
                    f"Neo4j vector index {name} similarity is incompatible with configured embeddings"
                )
            if config.get("labelsOrTypes") != [label] or config.get("properties") != [
                "embedding"
            ]:
                raise RuntimeError(
                    f"Neo4j vector index {name} target is incompatible with candidate schema"
                )

    def is_ready(self, inspection: SchemaInspection) -> bool:
        available = inspection.constraints | frozenset(inspection.indexes)
        return self.required_names <= available and all(
            inspection.indexes.get(name) == "ONLINE"
            for name in self.required_names
            if name.endswith("_idx")
        )


__all__ = [
    "CONSTRAINTS",
    "INDEXES",
    "CandidateGraphSchema",
    "SCHEMA_VERSION",
    "SchemaInspection",
    "VECTOR_INDEX_NAMES",
    "vector_indexes",
]
