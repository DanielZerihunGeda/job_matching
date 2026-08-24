"""Neo4j vector-index startup compatibility checks."""

import pytest

from job_matching.db.neo4j_schema import CandidateGraphSchema, SchemaInspection


class UnusedConnector:
    pass


def inspection_with_vector_config(dimensions: int) -> SchemaInspection:
    return SchemaInspection(
        server_version="2026.01.3",
        constraints=frozenset(),
        indexes={
            "role_embedding_vector_idx": "ONLINE",
            "project_embedding_vector_idx": "ONLINE",
        },
        vector_indexes={
            "role_embedding_vector_idx": {
                "dimensions": dimensions,
                "similarity": "cosine",
                "labelsOrTypes": ["Role"],
                "properties": ["embedding"],
            },
            "project_embedding_vector_idx": {
                "dimensions": dimensions,
                "similarity": "cosine",
                "labelsOrTypes": ["Project"],
                "properties": ["embedding"],
            },
        },
        apoc_available=False,
    )


def test_existing_vector_index_dimension_mismatch_fails_safely() -> None:
    schema = CandidateGraphSchema(UnusedConnector(), embedding_dimensions=768)

    with pytest.raises(RuntimeError, match="dimension"):
        schema.validate_vector_indexes(inspection_with_vector_config(1536))
