import pytest

from job_matching.services.agent_search.guard import guard_query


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
        "WITH $c1Vector AS x",
        "WITH toString(p.embedding) AS x",
    ],
)
def test_refuses_unsafe_queries(fragment):
    with pytest.raises(ValueError):
        guard_query(f"MATCH (c) {fragment} RETURN c LIMIT 5")


@pytest.mark.parametrize(
    "suffix", ["", "LIMIT 201", "LIMIT $n", "LIMIT 1+500", "// LIMIT 1", "LIMIT -1"]
)
def test_must_end_with_literal_bounded_limit(suffix):
    with pytest.raises(ValueError):
        guard_query(f"MATCH (c) RETURN c {suffix}")


def test_ignores_literals_and_comments_and_allows_read_patterns():
    assert guard_query("""MATCH (c)-[:HAS_SKILL]->(s)
      WITH [term IN $c1Terms WHERE term IN ['DELETE','a'] | toLower(term)] AS terms
      /* $c2Terms */ RETURN terms, '$c3Terms' LIMIT 200 // comment""") == {"c1Terms"}
    guard_query(
        "CALL db.index.vector.queryNodes('idx', 5, $c1Vector) YIELD node RETURN node LIMIT 5"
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
        guard_query(query)


@pytest.mark.parametrize("assignment", ["1", "0.99", "(1.0)", "toFloat(1)"])
def test_unused_parameter_cannot_justify_a_constant_score(assignment):
    with pytest.raises(ValueError):
        guard_query(
            "MATCH (c) WITH c, $c1Terms AS unused RETURN c.candidateId AS candidateId, "
            "[{criterionId:'c1',matched:'constant',score:"
            + assignment
            + "}] AS evidence LIMIT 20"
        )
