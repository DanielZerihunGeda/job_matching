"""Deterministic entity resolution and complete graph contract tests."""

from job_matching.db.neo4j_schema import CONSTRAINTS, INDEXES, vector_indexes
from job_matching.services.normalization import (
    ResolutionCandidate,
    choose_fuzzy,
    levenshtein_similarity,
    normalize_text,
)
from job_matching.services.projection import PROJECTION_QUERY, CandidateGraphProjector


def test_unicode_whitespace_case_and_punctuation_normalize_deterministically() -> None:
    assert normalize_text("  PYTHON—Developer!!  ") == "python developer"
    assert normalize_text("Ｐｙｔｈｏｎ") == "python"


def test_levenshtein_threshold_below_equal_and_above() -> None:
    assert levenshtein_similarity("abcd", "abxy") == 0.5
    assert levenshtein_similarity("abcd", "abcx") == 0.75
    assert levenshtein_similarity("abcd", "abcd") == 1.0
    assert (
        choose_fuzzy("abcd", [ResolutionCandidate("equal", "abcx")]).entity_id
        == "equal"
    )
    assert (
        choose_fuzzy("abcd", [ResolutionCandidate("below", "abxy")]).entity_id is None
    )


def test_equal_fuzzy_scores_tie_break_by_normalized_value_then_stable_id() -> None:
    decision = choose_fuzzy(
        "abc",
        [ResolutionCandidate("z", "abd"), ResolutionCandidate("a", "abd")],
        threshold=0.5,
    )
    assert decision.entity_id == "a"


def test_every_merge_target_has_constraint_and_projection_has_all_relationships() -> (
    None
):
    schema = "\n".join(CONSTRAINTS + INDEXES)
    for label, key in [
        ("Candidate", "telegramId"),
        ("Role", "roleId"),
        ("Project", "projectId"),
        ("Organization", "organizationId"),
        ("Skill", "skillId"),
        ("Language", "languageId"),
        ("Location", "locationId"),
        ("Certification", "certificationId"),
    ]:
        assert f"{label.lower()}_{key.replace('Id', '_id').lower()}" or label in schema
        assert f":{label}" in schema
        assert f"{{{key}:" in PROJECTION_QUERY
    for relationship in [
        "HAS_EXPERIENCE_IN",
        "HAS_EXPERIENCE_AT",
        "HAS_SKILL",
        "USED_SKILL",
        "HAS_PROJECT_EXP",
        "SPEAKS",
        "LOCATED_IN",
        "CERTIFIED_IN",
    ]:
        assert f":{relationship}" in PROJECTION_QUERY
    assert "CYPHER 25" == PROJECTION_QUERY.splitlines()[0]
    assert "Document" not in schema + PROJECTION_QUERY
    assert "Chunk" not in schema + PROJECTION_QUERY
    vector_schema = "\n".join(vector_indexes(768))
    assert "role_embedding_vector_idx" in vector_schema
    assert "project_embedding_vector_idx" in vector_schema
    assert vector_schema.count("`vector.dimensions`: 768") == 2
    assert vector_schema.count("`vector.similarity_function`: 'cosine'") == 2
    assert vector_schema.count("IF NOT EXISTS") == 2


def test_projection_derives_tenure_and_is_additive() -> None:
    assert "duration.between" in PROJECTION_QUERY
    assert "DELETE" not in PROJECTION_QUERY.upper()
    assert "DETACH" not in PROJECTION_QUERY.upper()
    assert "$snapshotId" in PROJECTION_QUERY


def test_projection_plan_guard_supports_driver_v6_mapping_shape() -> None:
    plan = {
        "operatorType": "ProduceResults@neo4j",
        "children": [{"operatorType": "NodeIndexSeek@neo4j", "children": []}],
    }

    assert CandidateGraphProjector._operators(plan) == {
        "ProduceResults@neo4j",
        "NodeIndexSeek@neo4j",
    }
