import pytest

from job_matching.schemas.matching import CriterionKind
from job_matching.services.agent_search.guard import guard_query, guard_read


@pytest.mark.parametrize(
    "fragment",
    [
        "CREATE (n)",
        "INSERT (n)",
        "MERGE (n)",
        "DETACH DELETE c",
        "SET c.n=1",
        "REMOVE c.n",
        "DROP INDEX i",
        "LoAd/**/ CSV FROM 'x' AS row",
        "SHOW DATABASES",
        "USE foo",
        "PROFILE",
        "EXPLAIN",
        "FOREACH (x IN [] | DELETE c)",
        "CALL dbms.components",
        "CALL db . index . vector . queryRelationships()",
        "CALL apoc.cypher.run('x',{})",
        "WITH apoc . load /**/ . json('x') AS n",
        "WITH foo.bar.size(c) AS x",
        "RETURN 1; MATCH (c)",
        "WITH c.`email` AS x",
        r"WITH c.\u0065mail AS x",
        "WITH c . /**/ EmAiL AS x",
        "WITH c['name'] AS x",
        "WITH c /**/ [$key] AS x",
        "WITH (c)['phone'] AS x",
        "WITH keys(c) AS x",
        "WITH properties(c) AS x",
        "WITH c { .* } AS x",
        "WITH criterion.vector AS x",
        "WITH toString(p.embedding) AS x",
    ],
)
def test_refuses_unsafe_queries(fragment):
    with pytest.raises(ValueError):
        guard_read(f"MATCH (c) {fragment} RETURN c LIMIT 5")


@pytest.mark.parametrize(
    "suffix", ["", "LIMIT 201", "LIMIT $n", "LIMIT 1+500", "// LIMIT 1", "LIMIT -1"]
)
def test_must_end_with_literal_bounded_limit(suffix):
    with pytest.raises(ValueError):
        guard_read(f"MATCH (c) RETURN c {suffix}")


def test_ignores_literals_and_comments_and_allows_read_patterns():
    assert guard_read("""MATCH (c)-[:HAS_SKILL]->(s)
      WITH [term IN $criteria WHERE term IN ['DELETE','a'] | toLower(term)] AS terms
      /* $c2Terms */ RETURN terms, '$c3Terms' LIMIT 200 // comment""") == {"criteria"}
    guard_read(
        "CALL db.index.vector.queryNodes('idx', 5, criterion.vector) YIELD node RETURN node LIMIT 5"
    )


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (c) UNSUPPORTED c RETURN c LIMIT 1",
        "CALL db.index.vector.queryNodes.other YIELD node RETURN node LIMIT 1",
        "MATCH (c) WITH c AS result RETURN result /* gap */ ['name'] LIMIT 1",
        "MATCH (c) WITH c AS word RETURN word[$field] LIMIT 1",
        "MATCH (c) RETURN c.email AS name LIMIT 1",
        "MATCH (c) RETURN c, properties /**/ (c) LIMIT 2",
        "MATCH (c) WITH c AS unwind RETURN unwind['phone'] LIMIT 1",
    ],
)
def test_read_subset_fails_closed(query):
    with pytest.raises(ValueError):
        guard_read(query)


@pytest.mark.parametrize("assignment", ["1", "0.99", "(1.0)", "toFloat(1)"])
def test_unused_parameter_cannot_justify_a_constant_score(assignment):
    with pytest.raises(ValueError):
        guard_read(
            "MATCH (c) WITH c, $criteria AS unused RETURN c.candidateId AS candidateId, "
            "[{criterionId:'c1',matched:'constant',score:"
            + assignment
            + "}] AS evidence LIMIT 20"
        )


def test_batch_guard_checks_paths_parameters_and_vector_use():
    skill = """MATCH (c:Candidate) WHERE $candidateIds IS NULL OR c.candidateId IN $candidateIds
    UNWIND $criteria AS criterion OPTIONAL MATCH (c)-[:HAS_SKILL]->(n:Skill)
    RETURN n.name, criterion.terms LIMIT 200"""
    guard_query(skill, "skill")
    work = skill.replace(
        "[:HAS_SKILL]->(n:Skill)", "[:HAS_PROJECT]->(n:Project)"
    ).replace(
        "n.name, criterion.terms",
        "vector.similarity.cosine(n.embedding, criterion.vector)",
    )
    guard_query(work, "work")
    industry = skill.replace(
        "[:HAS_SKILL]->(n:Skill)",
        "[x:HAS_EXPERIENCE_IN]->(n:Role) OPTIONAL MATCH (o:Organization {organizationId: x.organizationId})",
    ).replace("n.name", "o.industry")
    guard_query(industry, "industry")
    refused: list[tuple[str, CriterionKind]] = [
        (skill, "work"),
        (work, "skill"),
        (industry.replace("o.industry", "o.name"), "industry"),
        (
            industry.replace("OPTIONAL MATCH (o:", "OPTIONAL MATCH (n)-[:AT]->(o:"),
            "industry",
        ),
        (skill.replace("$candidateIds", "null"), "skill"),
        (skill.replace("$criteria", "$unknown"), "skill"),
        (skill.replace("(c)-", "(another)-"), "skill"),
        (work.replace("RETURN", "RETURN criterion.vector,"), "work"),
        (work.replace("RETURN", "RETURN collect({matched:criterion.vector}),"), "work"),
        (work.replace("RETURN", "RETURN criterion,"), "work"),
        (work.replace("RETURN", "RETURN $criteria,"), "work"),
    ]
    for query, kind in refused:
        with pytest.raises(ValueError):
            guard_query(query, kind)


def test_each_instruction_example_passes_only_for_its_kind():
    from typing import get_args

    from job_matching.services.agent_search.instructions import example

    for kind in get_args(CriterionKind):
        assert {"candidateIds", "criteria"} <= guard_query(example(kind), kind)
        with pytest.raises(ValueError):
            guard_query(example(kind), "work" if kind != "work" else "skill")


@pytest.mark.parametrize(
    "extra",
    [
        "n.score,",
        "[(n)-[:HAS_SKILL]->(s:Skill) | s],",
        "[(n)-->(s) | s],",
    ],
)
def test_no_additional_facts_can_be_read_in_a_projection(extra):
    from job_matching.services.agent_search.instructions import example

    query = example("skill").replace(
        "RETURN c.candidateId", f"RETURN {extra} c.candidateId"
    )
    with pytest.raises(ValueError, match="HAS_SKILL"):
        guard_query(query, "skill")


def test_names_require_the_batch_terms():
    from job_matching.services.agent_search.instructions import example

    query = example("skill").replace("criterion.terms", "['javascript']")
    with pytest.raises(ValueError, match="terms"):
        guard_query(query, "skill")
