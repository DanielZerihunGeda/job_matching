"""Neo4j schema/replay integration test using synthetic profile data only."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest

from job_matching.core.config import EmbeddingSettings, Neo4jSettings
from job_matching.db import Neo4jConnector
from job_matching.db.neo4j_schema import CandidateGraphSchema
from job_matching.repositories.matching import CandidateMatchRepository
from job_matching.schemas import ParsedProfile, ProfileFacts
from job_matching.schemas.matching import RawSearchIntent, SemanticQuery
from job_matching.services.aliases import get_default_alias_resolver
from job_matching.services.matching import CandidateMatchingService
from job_matching.services.projection import CandidateGraphProjector
from job_matching.services.search_extraction import SEARCH_INTENT_SCHEMA_VERSION
from job_matching.services.search_intent import (
    SearchIntentResolver,
    compile_search_plan,
)
from tests.test_profile_schema import minimal_payload

URI = os.getenv("TEST_NEO4J_URI")
pytestmark = pytest.mark.skipif(not URI, reason="TEST_NEO4J_URI is not configured")


@pytest.mark.integration
async def test_projection_replay_has_one_candidate_and_no_document_chunk_nodes() -> (
    None
):
    settings = Neo4jSettings(
        uri=URI,
        username=os.getenv("TEST_NEO4J_USERNAME", "neo4j"),
        password=os.getenv("TEST_NEO4J_PASSWORD", ""),
        database=os.getenv("TEST_NEO4J_DATABASE", "neo4j"),
    )
    connector = Neo4jConnector(settings, environment="testing")
    await connector.start()
    try:
        await CandidateGraphSchema(connector, EmbeddingSettings().dimensions).apply()
        candidate_id, document_id, snapshot_id = uuid4(), uuid4(), uuid4()
        telegram_id = candidate_id.int % 8_000_000_000_000_000_000
        payload = minimal_payload()
        payload["projects"][0]["name"] = f"Capability {uuid4().hex}"
        profile = ParsedProfile.from_facts(
            ProfileFacts.model_validate(payload),
            candidate_id=candidate_id,
            telegram_id=telegram_id,
            document_id=document_id,
        )
        vector = [0.0] * 1535 + [1.0]
        model = f"model-{uuid4().hex}"
        profile = profile.model_copy(
            update={
                "projects": [
                    item.model_copy(
                        update={
                            "embedding": vector,
                            "embedding_model": model,
                        }
                    )
                    for item in profile.projects
                ],
            }
        )
        projector = CandidateGraphProjector(connector, settings)
        await projector.explain(
            profile,
            snapshot_id=snapshot_id,
        )
        await projector.project(
            profile, snapshot_id=snapshot_id, projection_version="candidate-profile-v2"
        )
        await projector.project(
            profile, snapshot_id=snapshot_id, projection_version="candidate-profile-v2"
        )
        result = await connector.execute_read(
            "CYPHER 25 MATCH (c:Candidate {telegramId:$telegramId}) RETURN count(c) AS candidates, count { (c)-[:HAS_EXPERIENCE_IN]->(:Role) } AS roles",
            {"telegramId": telegram_id},
        )
        assert result.records[0]["candidates"] == 1
        assert result.records[0]["roles"] == 1
        embedding_result = await connector.execute_read(
            "CYPHER 25 MATCH (c:Candidate {telegramId:$telegramId})-[:HAS_EXPERIENCE_IN]->(r:Role) "
            "MATCH (c)-[:HAS_PROJECT]->(p:Project) "
            "RETURN keys(r) AS roleKeys, "
            "size(p.embedding) AS projectDimensions, p.embeddingModel AS projectModel LIMIT 1",
            {"telegramId": telegram_id},
        )
        embedding_record = embedding_result.records[0]
        assert set(embedding_record["roleKeys"]) == {
            "roleId",
            "name",
            "canonicalKey",
            "aliases",
        }
        assert embedding_record["projectDimensions"] == 1536
        assert embedding_record["projectModel"] == model
        index_result = await connector.execute_read(
            "CYPHER 25 SHOW VECTOR INDEXES YIELD name,state,options "
            "RETURN name,state,options"
        )
        assert {record["name"] for record in index_result.records} == {
            "project_embedding_vector_idx",
        }
        assert all(record["state"] == "ONLINE" for record in index_result.records)
        assert all(
            record["options"]["indexConfig"]["vector.dimensions"] == 1536
            for record in index_result.records
        )
        semantic_query = SemanticQuery(
            signalId="project-semantic",
            query="synthetic engineering",
            sourceText="synthetic engineering",
            strength="preferred",
            weight=1,
        )
        repository = CandidateMatchRepository(connector, candidate_set_limit=100)
        explained = await repository.explain(
            vector, embedding_model=model
        )
        assert set(explained) == {
            "eligible",
            "facts",
            "exact_project",
            "ann_project",
        }
        exact_scores = await repository.semantic_scores(
            semantic_query,
            vector,
            [str(candidate_id)],
            embedding_model=model,
            embedding_dimensions=1536,
            exact=True,
            ann_top_k=10,
            result_limit=100,
        )
        ann_scores = await repository.semantic_scores(
            semantic_query,
            vector,
            [str(candidate_id)],
            embedding_model=model,
            embedding_dimensions=1536,
            exact=False,
            ann_top_k=100,
            result_limit=100,
        )
        assert exact_scores[str(candidate_id)] == pytest.approx(1)
        assert ann_scores[str(candidate_id)] == pytest.approx(1)
        prohibited = await connector.execute_read(
            "CYPHER 25 CALL () { MATCH (n:Document) RETURN count(n) AS value "
            "UNION ALL MATCH (n:Chunk) RETURN count(n) AS value } "
            "RETURN sum(value) AS count"
        )
        assert prohibited.records[0]["count"] == 0
    finally:
        await connector.close()


@pytest.mark.integration
async def test_alias_reuse_repeatable_search_and_no_search_writes() -> None:
    settings = Neo4jSettings(
        uri=URI,
        username=os.getenv("TEST_NEO4J_USERNAME", "neo4j"),
        password=os.getenv("TEST_NEO4J_PASSWORD", ""),
        database=os.getenv("TEST_NEO4J_DATABASE", "neo4j"),
    )
    connector = Neo4jConnector(settings, environment="testing")
    await connector.start()
    try:
        await CandidateGraphSchema(connector, 1536).apply()
        projector = CandidateGraphProjector(
            connector, settings, get_default_alias_resolver()
        )
        candidate_ids = []
        for skill_name in ("JS", "JavaScript"):
            payload = minimal_payload()
            payload["skills"][0]["name"] = skill_name
            payload["locations"][0] = {
                "local_id": "location-1",
                "city": "Addis Ababa",
                "country": "ET",
            }
            candidate_id, document_id = uuid4(), uuid4()
            candidate_ids.append(str(candidate_id))
            profile = ParsedProfile.from_facts(
                ProfileFacts.model_validate(payload),
                candidate_id=candidate_id,
                telegram_id=candidate_id.int % 8_000_000_000_000_000_000,
                document_id=document_id,
            )
            await projector.project(
                profile, snapshot_id=uuid4(), projection_version="candidate-profile-v2"
            )
        alias_count = await connector.execute_read(
            "CYPHER 25 MATCH (skill:Skill {canonicalKey:$key}) RETURN count(skill) AS count LIMIT 1",
            {"key": "skill:javascript"},
        )
        assert alias_count.records[0]["count"] == 1
        alias_properties = await connector.execute_read(
            "CYPHER 25 MATCH (skill:Skill {canonicalKey:$key}) "
            "RETURN skill.aliases AS aliases LIMIT 1",
            {"key": "skill:javascript"},
        )
        assert alias_properties.records[0]["aliases"] == ["js"]

        suffix = uuid4().hex
        novel_canonical = f"Quantum Flux {suffix}"
        observations = [f"QF-{suffix[:8]}", f"QSDK-{suffix[:8]}"]
        novel_key = "skill:" + novel_canonical.lower().replace(" ", "-")
        for observed in observations:
            payload = minimal_payload()
            payload["skills"][0].update(
                {
                    "name": novel_canonical,
                    "aliases": [observed],
                }
            )
            candidate_id, document_id = uuid4(), uuid4()
            profile = ParsedProfile.from_facts(
                ProfileFacts.model_validate(payload),
                candidate_id=candidate_id,
                telegram_id=candidate_id.int % 8_000_000_000_000_000_000,
                document_id=document_id,
            )
            await projector.project(
                profile, snapshot_id=uuid4(), projection_version="candidate-profile-v2"
            )
        novel = await connector.execute_read(
            "CYPHER 25 MATCH (skill:Skill {canonicalKey:$key}) "
            "RETURN count(skill) AS count,skill.aliases AS aliases LIMIT 1",
            {"key": novel_key},
        )
        assert novel.records[0]["count"] == 1
        assert novel.records[0]["aliases"] == observations

        raw = RawSearchIntent.model_validate(
            {
                "schemaVersion": SEARCH_INTENT_SCHEMA_VERSION,
                "requirements": [
                    {
                        "requirementType": "skill",
                        "rawValue": "JS",
                        "sourceText": "JavaScript required",
                        "strength": "preferred",
                        "requestedWeight": 1,
                    }
                ],
                "semanticRequirements": [],
                "unsupportedRequirements": [],
            }
        )
        plan = compile_search_plan(
            SearchIntentResolver(get_default_alias_resolver()).resolve(raw)
        )
        repository = CandidateMatchRepository(connector, candidate_set_limit=10_000)
        shared_alias = f"ambiguous-{uuid4().hex}"
        await connector.execute_write(
            "CYPHER 25 CREATE (:Skill {skillId:$one,canonicalKey:$oneKey,name:'One',aliases:[$alias]}) "
            "CREATE (:Skill {skillId:$two,canonicalKey:$twoKey,name:'Two',aliases:[$alias]})",
            {
                "one": str(uuid4()),
                "two": str(uuid4()),
                "oneKey": f"skill:one-{uuid4().hex}",
                "twoKey": f"skill:two-{uuid4().hex}",
                "alias": shared_alias,
            },
        )
        ambiguous = await repository.resolve_alias("skill", shared_alias)
        assert ambiguous.status == "ambiguous"
        before = await connector.execute_read(
            "CYPHER 25 MATCH (candidate:Candidate) OPTIONAL MATCH (candidate)-[rel]->() "
            "RETURN count(DISTINCT candidate) AS candidates,count(rel) AS relationships LIMIT 1"
        )
        eligible = await repository.eligible_candidate_ids(plan.hard_constraints)
        candidate_facts = await repository.candidate_facts(eligible)
        scorer = object.__new__(CandidateMatchingService)
        first = scorer._score(plan, candidate_facts, {}, 0)
        second = scorer._score(plan, candidate_facts, {}, 0)
        after = await connector.execute_read(
            "CYPHER 25 MATCH (candidate:Candidate) OPTIONAL MATCH (candidate)-[rel]->() "
            "RETURN count(DISTINCT candidate) AS candidates,count(rel) AS relationships LIMIT 1"
        )
        assert [item.model_dump() for item in first] == [
            item.model_dump() for item in second
        ]
        matched = {item.candidate_id for item in first if item.final_score == 1}
        assert set(candidate_ids) <= matched
        assert before.records[0].data() == after.records[0].data()
    finally:
        await connector.close()


@pytest.mark.integration
async def test_projection_trace_shows_fuzzy_comparisons():
    import json

    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from job_matching.tracing import Tracing, stage
    from tests.test_tracing import settings

    config = Neo4jSettings(
        uri=URI,
        username=os.getenv("TEST_NEO4J_USERNAME", "neo4j"),
        password=os.getenv("TEST_NEO4J_PASSWORD", ""),
        database=os.getenv("TEST_NEO4J_DATABASE", "neo4j"),
    )
    connector = Neo4jConnector(config, environment="testing")
    await connector.start()
    try:
        await CandidateGraphSchema(connector, 1536).apply()
        projector = CandidateGraphProjector(connector, config)
        base = "Zebratest" + uuid4().hex[:8]
        spans = InMemorySpanExporter()
        with Tracing(settings(), spans):
            for skill in (base, base + "x"):
                payload = minimal_payload()
                payload["skills"][0]["name"] = skill
                candidate = uuid4()
                profile = ParsedProfile.from_facts(
                    ProfileFacts.model_validate(payload),
                    candidate_id=candidate,
                    document_id=uuid4(),
                    telegram_id=candidate.int % 8_000_000_000_000_000_000,
                )
                with stage("graph.projection"):
                    await projector.project(
                        profile, snapshot_id=uuid4(), projection_version="v1"
                    )
        finished = spans.get_finished_spans()
        decisions = [
            json.loads(s.attributes["langfuse.observation.output"])
            for s in finished
            if s.name == "neo4j.entity_resolution"
        ]
        fuzzy = next(d for d in decisions if d["observed"] == base + "x")
        assert fuzzy["method"] == "fuzzy_reused"
        assert fuzzy["score"] > fuzzy["threshold"] == 0.85
        assert any(
            item["matched"].lower() == base.lower() and item["score"] == fuzzy["score"]
            for item in fuzzy["compared"]
        )
        merge = [s for s in finished if s.name == "neo4j.merge"][-1]
        assert merge.attributes["reused"] >= 1
        assert "Synthetic Person" not in str(merge.attributes)
    finally:
        await connector.close()


@pytest.mark.integration
async def test_match_trace_includes_rejected_and_limit_cut_candidates():
    import json

    import httpx
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from job_matching.main import create_app
    from job_matching.services.embeddings import OpenAICompatibleEmbeddingProvider
    from job_matching.services.search_extraction import (
        HTTPStructuredSearchLLM,
        SearchIntentExtractionService,
    )
    from job_matching.tracing import Tracing
    from tests.test_candidate_matching import raw_intent, text_requirement
    from tests.test_tracing import settings

    graph = Neo4jSettings(
        uri=URI,
        username=os.getenv("TEST_NEO4J_USERNAME", "neo4j"),
        password=os.getenv("TEST_NEO4J_PASSWORD", ""),
        database=os.getenv("TEST_NEO4J_DATABASE", "neo4j"),
    )
    connector = Neo4jConnector(graph, environment="testing")
    await connector.start()
    try:
        await CandidateGraphSchema(connector, 1536).apply()
        skill = "GraphSkill" + uuid4().hex[:16]
        ids = [str(uuid4()) for _ in range(3)]
        await connector.execute_write(
            "CYPHER 25 CREATE (s:Skill {name:$skill,canonicalKey:$skill,skillId:$skill}) "
            "WITH s UNWIND $ids AS id CREATE (c:Candidate {candidateId:id}) "
            "FOREACH (_ IN CASE WHEN id<>$excluded THEN [1] ELSE [] END | CREATE (c)-[:HAS_SKILL]->(s))",
            {"ids": ids, "excluded": ids[-1], "skill": skill},
        )
        hashes = []
        for capture, weight in [(True, 4), (False, 4), (True, 5)]:
            config = settings(capture)
            config.llm.endpoint = "https://provider.test/chat"
            config.embedding.endpoint = "https://provider.test/embeddings"
            config.embedding.dimensions = 1536
            requested = text_requirement("skill", skill)
            requested["requestedWeight"] = weight
            intent = raw_intent(
                [
                    requested,
                    text_requirement(
                        "skill", "ZZZ unknown mandatory requirement", "mandatory"
                    ),
                ],
                [
                    {
                        "requirementType": "project_meaning",
                        "query": "engineering",
                        "sourceText": "engineering",
                        "strength": "preferred",
                    }
                ],
            )
            replies = iter([{}, intent.model_dump(mode="json", by_alias=True)])

            def provider(request, replies=replies):
                if request.url.path == "/chat":
                    return httpx.Response(
                        200,
                        json={
                            "choices": [
                                {"message": {"content": json.dumps(next(replies))}}
                            ],
                            "usage": {"prompt_tokens": 23},
                        },
                    )
                return httpx.Response(
                    200, json={"data": [{"index": 0, "embedding": [0.54321] * 1536}]}
                )

            spans = InMemorySpanExporter()
            with Tracing(config, spans):
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(provider)
                ) as client:
                    service = CandidateMatchingService(
                        SearchIntentExtractionService(
                            config.llm, HTTPStructuredSearchLLM(config.llm, client)
                        ),
                        SearchIntentResolver(get_default_alias_resolver()),
                        CandidateMatchRepository(connector, candidate_set_limit=10000),
                        OpenAICompatibleEmbeddingProvider(config.embedding, client),
                        config.embedding,
                    )
                    app = create_app(config, candidate_matching_service=service)
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://test"
                    ) as api:
                        response = await api.post(
                            "/api/v1/candidate-matches",
                            headers={
                                "Authorization": f"Bearer {config.service_credential.get_secret_value()}"
                            },
                            json={
                                "jobDescription": "private@example.org "
                                + "engineering " * 500,
                                "scoreThreshold": 0.7,
                                "resultLimit": 1,
                            },
                        )
                        assert response.status_code == 200, response.text
                        assert len(response.json()["matches"]) == 1
            finished = spans.get_finished_spans()
            attrs = {s.name: s.attributes for s in finished}
            assert {
                "matching.alias_resolution",
                "neo4j.alias_lookup",
                "matching.compile_plan",
                "neo4j.eligible_candidates",
                "neo4j.candidate_facts",
                "embedding.query",
                "matching.semantic",
                "neo4j.vector_search",
                "matching.score",
            } <= attrs.keys()
            assert len([s for s in finished if s.name == "llm.search_intent"]) == 2
            assert len({s.context.trace_id for s in finished}) == 1
            hashes.append(
                attrs["POST /api/v1/candidate-matches"][
                    "langfuse.trace.metadata.scoring_weights_hash"
                ]
            )
            assert "private@example.org" not in str(attrs) and "0.54321" not in str(
                attrs
            )
            for query in (
                "neo4j.eligible_candidates",
                "neo4j.candidate_facts",
                "neo4j.alias_lookup",
                "neo4j.vector_search",
            ):
                assert attrs[query]["langfuse.observation.type"] == "retriever"
            assert attrs["matching.semantic"]["langfuse.observation.type"] == "chain"
            assert attrs["matching.score"]["returnedMatchCount"] == 1
            if capture:
                root = attrs["POST /api/v1/candidate-matches"]
                request = json.loads(root["langfuse.observation.input"])
                assert "truncated 2000" in request["jobDescription"]
                assert request["resultLimit"] == 1 and request["scoreThreshold"] == 0.7
                result = json.loads(root["langfuse.observation.output"])
                assert result["provisional"]
                assert (
                    result["matches"][0]["candidateId"]
                    == response.json()["matches"][0]["candidateId"]
                )
                assert len(result["matches"]) == 1
                assert (
                    "truncated 2000"
                    in attrs["llm.search_intent"]["langfuse.observation.input"]
                )
                assert attrs["llm.search_intent"]["gen_ai.usage.input_tokens"] == 23
                assert (
                    "sha256" in attrs["embedding.query"]["langfuse.observation.output"]
                )
                plan = json.loads(
                    attrs["matching.compile_plan"]["langfuse.observation.output"]
                )
                assert plan["provisional"] and plan["unresolved_mandatory_requirements"]
                scores = json.loads(
                    attrs["matching.score"]["langfuse.observation.output"]
                )
                assert [s["rank"] for s in scores if s["qualifying"]] == [1, 2]
                assert scores[1]["cut_by_limit"]
                rejected = next(s for s in scores if s["candidate_id"] == ids[-1])
                assert (
                    not rejected["qualifying"] and rejected["signals"][0]["score"] == 0
                )
                assert rejected["signals"][0]["weight"] == weight
            else:
                assert all(
                    "langfuse.observation." + k not in str(attrs)
                    for k in ("input", "output", "metadata")
                )
        assert hashes[0] == hashes[1] != hashes[2]
    finally:
        await connector.close()


@pytest.fixture
async def graph():
    settings = Neo4jSettings(
        uri=URI,
        username=os.getenv("TEST_NEO4J_USERNAME", "neo4j"),
        password=os.getenv("TEST_NEO4J_PASSWORD", ""),
        database=os.getenv("TEST_NEO4J_DATABASE", "neo4j"),
    )
    connector = Neo4jConnector(settings, environment="testing")
    await connector.start()
    try:
        await CandidateGraphSchema(connector, 1536).apply()
        yield connector, CandidateGraphProjector(connector, settings)
    finally:
        await connector.close()


def graph_profile(candidate, **fields):
    return ParsedProfile.from_facts(
        ProfileFacts.model_validate(
            {
                "schema_version": "candidate-profile-v2",
                "candidate": {"full_name": "Test Person"},
                **fields,
            }
        ),
        candidate_id=candidate,
        telegram_id=candidate.int % 8_000_000_000_000_000_000,
        document_id=uuid4(),
    )


@pytest.mark.integration
async def test_shared_entities_respect_composite_identity_and_concurrent_creation(
    graph,
):
    import asyncio

    from job_matching.domain import ErrorCode, IngestionError

    connector, projector = graph
    name = "Agency " + uuid4().hex

    async def submit(index):
        profile = graph_profile(
            uuid4(),
            organizations=[{"local_id": "o", "name": name}],
            locations=[
                {
                    "local_id": "l",
                    "city": ["Addis Ababa", "Addis Abeba", "Adama"][index],
                    "country": [
                        "ET",
                        "Federal Democratic Republic of Ethiopia",
                        "Ethiopia",
                    ][index],
                }
            ],
            certifications=[
                {
                    "local_id": "a",
                    "name": "AI Agents",
                    "issuer": ["Hugging Face", "DeepLearning.AI", "Hugging Face"][
                        index
                    ],
                },
                {
                    "local_id": "d",
                    "name": "DevOps with Docker",
                    "issuer": [None, "/", "Issuer"][index],
                },
            ],
        )
        snapshot = uuid4()
        try:
            await projector.project(
                profile, snapshot_id=snapshot, projection_version="v2"
            )
        except IngestionError as exc:
            assert exc.retryable and exc.code == ErrorCode.NEO4J_CONSTRAINT_CONFLICT
            await projector.project(
                profile, snapshot_id=snapshot, projection_version="v2"
            )
            return True
        return False

    conflicts = await asyncio.gather(submit(0), submit(1))
    await submit(2)
    result = await connector.execute_read(
        """CYPHER 25 RETURN
        count { (:Organization {name:$name}) } AS orgs,
        count { (n:Location) WHERE n.city IN ['Adama','Addis Ababa','Addis Abeba'] AND n.country='Ethiopia' } AS cities,
        count { (n:Certification) WHERE n.name IN ['AI Agents','DevOps with Docker'] } AS certs""",
        {"name": name},
    )
    assert result.records[0].data() == {"orgs": 1, "cities": 2, "certs": 4}
    assert sum(conflicts) == 1


@pytest.mark.integration
async def test_role_reuse_periods_promotion_and_evidence(graph):
    connector, projector = graph
    a, b = uuid4(), uuid4()
    for candidate, title, org, start, end in [
        (a, "ML Engineer", "UpWork Inc.", "2019-01-01", "2020-01-01"),
        (a, "ML Engineer", "Upwork", "2022-01-01", "2023-01-01"),
        (a, "ML Engineer", "Upwork", "2021-12-01", "2022-12-01"),
        (a, "Senior ML Engineer", "Upwork", "2023-01-01", None),
        (a, "ML Engineer", "Ease Engineering", "2024-01-01", None),
        (b, "ML Engineer", "Upwork", "2023-01-01", None),
    ]:
        profile = graph_profile(
            candidate,
            roles=[{"local_id": "r", "title": title}],
            organizations=[{"local_id": "o", "name": org}],
            role_organizations=[{"role_ref": "r", "organization_ref": "o"}],
            candidate_roles=[
                {
                    "role_ref": "r",
                    "from_date": start,
                    "to_date": end,
                    "is_current": not end,
                    "engagement_type": "contract" if end else "FT",
                }
            ],
            skills=[{"local_id": "s", "name": "Python"}],
            candidate_skills=[
                {"skill_ref": "s", "evidence": "stated" if end else "inferred"}
            ],
        )
        await projector.project(profile, snapshot_id=uuid4(), projection_version="v2")
    rows = await connector.execute_read(
        """CYPHER 25 MATCH (c:Candidate)-[p:HAS_EXPERIENCE_IN]->(r:Role)
        MATCH (o:Organization {organizationId:p.organizationId})
        WHERE c.candidateId IN $ids AND EXISTS { (r)-[:AT]->(o) }
        RETURN c.candidateId=$a AS first,o.name AS org,collect(DISTINCT r.name) AS roles,
               count(p) AS periods,collect(p.seniority) AS levels ORDER BY org,first DESC""",
        {"ids": [str(a), str(b)], "a": str(a)},
    )
    title = ["Machine Learning Engineer"]
    assert [r.data() for r in rows.records] == [
        {"first": True, "org": "Ease Engineering", "roles": title, "periods": 1, "levels": []},
        {"first": True, "org": "Upwork", "roles": title, "periods": 3, "levels": ["senior"]},
        {"first": False, "org": "Upwork", "roles": title, "periods": 1, "levels": []},
    ]
    rows = await connector.execute_read(
        "CYPHER 25 MATCH (:Candidate {candidateId:$id})-[s:HAS_SKILL]->() RETURN s.evidence AS evidence",
        {"id": str(a)},
    )
    assert rows.records[0]["evidence"] == "stated"


def vector(*head):
    return [float(value) for value in head] + [0.0] * (1536 - len(head))


def project_profile(
    owner, name, embedding, model, *, in_role=False, title="AI Engineer", **fields
):
    return graph_profile(
        owner,
        roles=[{"local_id": "r", "title": title}],
        candidate_roles=[{"role_ref": "r"}],
        projects=[
            {
                "local_id": "p",
                "name": name,
                "embedding": embedding,
                "embedding_model": model,
                **fields,
            }
        ],
        candidate_projects=[{"project_ref": "p"}],
        role_projects=[{"role_ref": "r", "project_ref": "p"}] if in_role else [],
    )


@pytest.mark.integration
async def test_projects_are_shared_by_name_then_by_meaning(graph):
    connector, projector = graph
    a, b = uuid4(), uuid4()
    tag = uuid4().hex
    first, second = f"v1-{tag}", f"v2-{tag}"
    for owner, name, vec, model, in_role, text in [
        (a, "Tune models", vector(1, 0), first, True, "Original"),
        # Same meaning, other wording.
        (b, "Adapt language models", vector(0.99, 0.01), first, False, "Reworded"),
        # Same name, unrelated text: the name decides and the text stays.
        (b, "Tune  Models", vector(0, 1), first, False, "Changed"),
        # Raw cosine 0.80 is 0.90 on Neo4j's scale and must stay separate.
        (b, "Nearby work", vector(0.8, 0.6), first, False, None),
        (b, "Other model", vector(1, 0), second, False, None),
    ]:
        name = name + " " + tag
        profile = project_profile(owner, name, vec, model, in_role=in_role, description=text)
        snapshot = uuid4()
        for _ in range(2):
            await projector.project(
                profile, snapshot_id=snapshot, projection_version="v2"
            )
    rows = await connector.execute_read(
        """CYPHER 25 MATCH (c:Candidate)-[h:HAS_PROJECT]->(p:Project)
        WHERE c.candidateId IN $ids
        RETURN p.name AS name,p.description AS text,count(DISTINCT c) AS people,count(h) AS links,
               EXISTS { (:Role)-[:HAS_PROJECT]->(p) } AS inRole ORDER BY name""",
        {"ids": [str(a), str(b)]},
    )
    assert [tuple(r.values()) for r in rows.records] == [
        ("Nearby work " + tag, None, 1, 1, False),
        ("Other model " + tag, None, 1, 1, False),
        ("Tune models " + tag, "Original", 2, 2, True),
    ]


@pytest.mark.integration
async def test_concurrent_new_role_and_project_end_as_one_node(graph):
    import asyncio

    from job_matching.domain import ErrorCode, IngestionError

    connector, projector = graph
    name, model = "Capability " + uuid4().hex, "m-" + uuid4().hex

    async def submit():
        profile = project_profile(uuid4(), name, vector(1), model, title=name)
        snapshot = uuid4()
        for _ in range(3):
            try:
                return await projector.project(
                    profile, snapshot_id=snapshot, projection_version="v2"
                )
            except IngestionError as exc:
                assert exc.code == ErrorCode.NEO4J_CONSTRAINT_CONFLICT
        raise AssertionError("projection kept conflicting")

    await asyncio.gather(submit(), submit())
    rows = await connector.execute_read(
        "CYPHER 25 MATCH (p:Project {name:$name}) RETURN count(p) AS nodes,sum(count { (:Candidate)-[:HAS_PROJECT]->(p) }) AS people",
        {"name": name},
    )
    assert rows.records[0].data() == {"nodes": 1, "people": 2}
    rows = await connector.execute_read(
        "CYPHER 25 MATCH (r:Role {name:$name}) RETURN count(r) AS nodes,sum(count { (:Candidate)-[:HAS_EXPERIENCE_IN]->(r) }) AS people",
        {"name": name},
    )
    assert rows.records[0].data() == {"nodes": 1, "people": 2}


@pytest.mark.integration
async def test_shared_role_never_mixes_two_candidates_evidence(graph):
    connector, projector = graph
    a, b = uuid4(), uuid4()
    tag = uuid4().hex
    model = "m-" + tag
    for owner, org, industry, name, vec, years in [
        (a, "Alpha " + tag, "Health " + tag, "Mine " + tag, vector(1, 0), 1),
        (b, "Zulu " + tag[::-1], "Mining " + tag, "Theirs " + tag, vector(0, 1), 3),
    ]:
        base = project_profile(owner, name, vec, model, in_role=True)
        data = base.model_dump(mode="json", exclude={"candidate"})
        data.update(
            organizations=[{"local_id": "o", "name": org, "industry": industry}],
            role_organizations=[{"role_ref": "r", "organization_ref": "o"}],
            candidate_roles=[
                {
                    "role_ref": "r",
                    "from_date": "2015-01-01",
                    "to_date": f"{2015 + years}-01-01",
                }
            ],
        )
        await projector.project(
            graph_profile(owner, **data), snapshot_id=uuid4(), projection_version="v2"
        )
    for org, expected in [("Alpha " + tag, []), ("Zulu " + tag[::-1], [str(b)])]:
        rows = await connector.execute_read(
            """CYPHER 25 MATCH (o:Organization {name:$org})
            MATCH (c:Candidate)-[p:HAS_EXPERIENCE_IN]->(:Role)-[:AT]->(o)
            WHERE p.organizationId=o.organizationId
            WITH c,sum(p.tenureYears) AS years WHERE years>=2 RETURN c.candidateId AS id""",
            {"org": org},
        )
        assert [r["id"] for r in rows.records] == expected
    repository = CandidateMatchRepository(connector, candidate_set_limit=10)
    mine, theirs = [
        next(f for f in await repository.candidate_facts([str(owner)]))
        for owner in (a, b)
    ]
    assert [len(f.industries) for f in (mine, theirs)] == [1, 1]
    assert mine.industries != theirs.industries
    assert [f.roles[0]["tenureYears"] for f in (mine, theirs)] == [1, 3]
    assert mine.roles[0]["titleKey"] == theirs.roles[0]["titleKey"]
    query = SemanticQuery(
        signalId="s", query="x", sourceText="x", strength="preferred", weight=1
    )
    for exact in (True, False):
        scores = await repository.semantic_scores(
            query,
            vector(0, 1),
            [str(a), str(b)],
            embedding_model=model,
            embedding_dimensions=1536,
            exact=exact,
            ann_top_k=100,
            result_limit=100,
        )
        assert scores[str(b)] == pytest.approx(1)
        # Orthogonal work scores 0.5 on Neo4j's scale; B's project would give 1.
        assert scores.get(str(a), 0) == pytest.approx(0.5, abs=0.01) or not exact


@pytest.mark.integration
async def test_period_without_dates_or_organization_is_not_duplicated(graph):
    connector, projector = graph
    owner = uuid4()
    for _ in range(2):
        await projector.project(
            graph_profile(
                owner,
                roles=[{"local_id": "r", "title": "Designer"}],
                candidate_roles=[{"role_ref": "r"}],
            ),
            snapshot_id=uuid4(),
            projection_version="v2",
        )
    rows = await connector.execute_read(
        "CYPHER 25 MATCH (:Candidate {candidateId:$id})-[p:HAS_EXPERIENCE_IN]->() RETURN count(p) AS n,collect(p.organizationId) AS orgs",
        {"id": str(owner)},
    )
    assert rows.records[0].data() == {"n": 1, "orgs": []}


@pytest.mark.integration
async def test_graph_holds_only_the_specified_properties(graph):
    connector, projector = graph
    owner = uuid4()
    payload = minimal_payload()
    payload["organizations"][0]["industry"] = "Software"
    payload["projects"][0].update(
        name="Capability " + uuid4().hex,
        project_type="personal",
        start_date="2020-01-01",
        embedding=vector(1),
        embedding_model="m-" + uuid4().hex,
    )
    profile = ParsedProfile.from_facts(
        ProfileFacts.model_validate(payload),
        candidate_id=owner,
        telegram_id=owner.int % 8_000_000_000_000_000_000,
        document_id=uuid4(),
    )
    await projector.project(profile, snapshot_id=uuid4(), projection_version="v2")
    named = {"name", "canonicalKey", "aliases"}
    nodes = {
        "Candidate": {"candidateId", "telegramId", "fullName", "email", "phone", "headline", "summary", "projectedSnapshots"},
        "Role": {"roleId"} | named,
        "Project": {"projectId", "name", "description", "embedding", "embeddingModel"},
        "Organization": {"organizationId", "industry", "industryCanonicalKey"} | named,
        "Skill": {"skillId", "category"} | named,
        "Language": {"languageId"} | named,
        "Certification": {"certificationId", "issuer", "issuerCanonicalKey"} | named,
        "Location": {"locationId", "canonicalKey", "aliases", "city", "cityCanonicalKey", "country", "countryCanonicalKey"},
    }
    edges = {
        "HAS_EXPERIENCE_IN": {"organizationId", "from", "to", "isCurrent", "engagementType", "seniority", "tenureYears"},
        "HAS_SKILL": {"evidence", "proficiency"},
        "SPEAKS": {"proficiency", "isNative"},
        "CERTIFIED_IN": {"credentialId", "credentialUrl", "issueDate", "expiryDate"},
        "AT": set(), "HAS_PROJECT": set(), "USED_SKILL": set(), "LOCATED_IN": set(),
    }
    rows = await connector.execute_read(
        """CYPHER 25 MATCH (c:Candidate {candidateId:$id})-[r]->(n)
        OPTIONAL MATCH (n)-[s]->(m)
        UNWIND [[labels(c)[0],keys(c)],[type(r),keys(r)],[labels(n)[0],keys(n)],
                [type(s),keys(s)],[labels(m)[0],keys(m)]] AS pair
        WITH pair WHERE pair[0] IS NOT NULL RETURN DISTINCT pair[0] AS kind,pair[1] AS keys""",
        {"id": str(owner)},
    )
    seen = {}
    for row in rows.records:
        seen.setdefault(row["kind"], set()).update(row["keys"])
    allowed = nodes | edges
    assert seen.keys() == allowed.keys()
    assert {k: v - allowed[k] for k, v in seen.items() if v - allowed[k]} == {}
    listed = await connector.execute_read(
        "CYPHER 25 SHOW INDEXES YIELD labelsOrTypes,properties WHERE labelsOrTypes IS NOT NULL RETURN labelsOrTypes[0] AS kind,properties"
    )
    assert all(set(r["properties"]) <= allowed[r["kind"]] for r in listed.records)


@pytest.mark.integration
async def test_matching_groups_tenure_and_keeps_every_engagement(graph):
    connector, projector = graph
    owner = uuid4()
    profile = graph_profile(
        owner,
        roles=[{"local_id": "r", "title": "AI Engineer"}],
        candidate_roles=[
            {
                "role_ref": "r",
                "from_date": "2018-01-01",
                "to_date": "2019-07-01",
                "engagement_type": "contract",
            },
            {
                "role_ref": "r",
                "from_date": "2021-01-01",
                "to_date": "2023-01-01",
                "engagement_type": "FT",
            },
        ],
    )
    await projector.project(profile, snapshot_id=uuid4(), projection_version="v2")
    repository = CandidateMatchRepository(connector, candidate_set_limit=10)
    (facts,) = await repository.candidate_facts([str(owner)])
    (role,) = facts.roles
    assert role["tenureYears"] == 3.5
    assert set(role["engagementTypes"]) == {"contract", "full-time"}
    decision = await repository.resolve_alias("employment_type", "contract")
    assert decision.canonical_key == "employment:contract"


@pytest.mark.integration
async def test_new_credential_uses_existing_issuer_spelling(graph):
    connector, projector = graph
    owner = uuid4()
    for issuer, name in [
        ("DeepLearning.AI", "Course A"),
        ("DeepLearnin.AI", "Engineering"),
        ("DeepLearning.AI", "Engineering"),
    ]:
        profile = graph_profile(
            owner,
            certifications=[{"local_id": "c", "name": name, "issuer": issuer}],
            candidate_certifications=[{"certification_ref": "c"}],
        )
        await projector.project(profile, snapshot_id=uuid4(), projection_version="v2")
    result = await connector.execute_read(
        "CYPHER 25 MATCH (:Candidate {candidateId:$id})-[:CERTIFIED_IN]->(cert:Certification) RETURN collect(cert.issuer) AS issuers",
        {"id": str(owner)},
    )
    assert result.records[0]["issuers"] == ["DeepLearning.AI"] * 2


@pytest.mark.integration
async def test_concurrent_redelivery_and_overlapping_updates(graph):
    import asyncio

    connector, projector = graph
    owner = uuid4()
    snapshot = uuid4()

    def profile(start, level):
        return graph_profile(
            owner,
            roles=[{"local_id": "r", "title": "Designer"}],
            candidate_roles=[
                {
                    "role_ref": "r",
                    "from_date": start,
                    "seniority": level,
                    "is_current": True,
                }
            ],
        )

    await asyncio.gather(
        *(
            projector.project(
                profile("2022-01-01", None),
                snapshot_id=snapshot,
                projection_version="v2",
            )
            for _ in range(2)
        )
    )
    await projector.project(
        profile("2022-02-01", "senior"), snapshot_id=uuid4(), projection_version="v2"
    )
    result = await connector.execute_read(
        "CYPHER 25 MATCH (:Candidate {candidateId:$id})-[p:HAS_EXPERIENCE_IN]->(r:Role) RETURN count(r) AS total,collect(toString(p.from)) AS starts,collect(p.seniority) AS levels",
        {"id": str(owner)},
    )
    assert result.records[0].data() == {
        "total": 1,
        "starts": ["2022-01-01"],
        "levels": ["senior"],
    }


@pytest.mark.integration
async def test_projection_preserves_first_title_key_and_searchable_long_credentials(
    graph,
):
    connector, projector = graph
    owner = uuid4()
    name = "Specialized " + uuid4().hex * 3
    profile = graph_profile(
        owner,
        roles=[
            {"local_id": "a", "title": "Software Engineer"},
            {"local_id": "b", "title": "Software Engineerr"},
        ],
        candidate_roles=[{"role_ref": "a"}, {"role_ref": "b"}],
        certifications=[
            {
                "local_id": "cc",
                "name": name,
                "issuer": "Example Certification Institute for International Engineering",
            }
        ],
    )
    await projector.project(profile, snapshot_id=uuid4(), projection_version="v2")
    result = await connector.execute_read(
        "CYPHER 25 MATCH (:Candidate {candidateId:$id})-[:HAS_EXPERIENCE_IN]->(role:Role) RETURN role.canonicalKey AS key",
        {"id": str(owner)},
    )
    assert [r["key"] for r in result.records] == ["role-title:software-engineer"]
    repo = CandidateMatchRepository(connector, candidate_set_limit=10)
    assert (await repo.resolve_alias("certification", name)).status == "resolved"


@pytest.mark.integration
async def test_paged_resolution_uses_aliases_and_preserves_original_name(graph):
    connector, projector = graph
    owner = uuid4()
    projector.settings.fuzzy_candidate_limit = 2
    name = "Zulu" + uuid4().hex
    alias = "Short" + uuid4().hex[:6]
    for observed, alternate in [
        (name, alias),
        (alias, alias.upper()),
        (name + "x", alias.upper()),
    ]:
        profile = graph_profile(
            owner,
            skills=[{"name": observed, "local_id": "x", "aliases": [alternate]}],
            candidate_skills=[{"skill_ref": "x"}],
        )
        await projector.project(profile, snapshot_id=uuid4(), projection_version="v2")
    result = await connector.execute_read(
        "CYPHER 25 MATCH (:Candidate {candidateId:$id})-[:HAS_SKILL]->(s:Skill) RETURN s.name AS name,s.aliases AS aliases",
        {"id": str(owner)},
    )
    assert [r.data() for r in result.records] == [
        {"name": name, "aliases": [alias]}
    ]
