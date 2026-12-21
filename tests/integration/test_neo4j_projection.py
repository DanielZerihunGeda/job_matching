"""Neo4j schema/replay integration test using synthetic profile data only."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest

from job_matching.core.config import EmbeddingSettings, Neo4jSettings
from job_matching.db import Neo4jConnector
from job_matching.db.neo4j_schema import CandidateGraphSchema
from job_matching.repositories.matching import CandidateMatchRepository
from job_matching.schemas import LLMProfile, ParsedProfile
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
        await CandidateGraphSchema(
            connector, EmbeddingSettings().dimensions
        ).apply()
        candidate_id, document_id, snapshot_id = uuid4(), uuid4(), uuid4()
        telegram_id = candidate_id.int % 8_000_000_000_000_000_000
        profile = ParsedProfile.from_llm(
            LLMProfile.model_validate(minimal_payload()),
            candidate_id=candidate_id,
            telegram_id=telegram_id,
            document_id=document_id,
        )
        vector = [0.0] * 1535 + [1.0]
        profile = profile.model_copy(
            update={
                "roles": [
                    item.model_copy(
                        update={
                            "embedding": vector,
                            "embedding_model": "text-embedding-3-small",
                        }
                    )
                    for item in profile.roles
                ],
                "projects": [
                    item.model_copy(
                        update={
                            "embedding": vector,
                            "embedding_model": "text-embedding-3-small",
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
            projection_version="candidate-profile-v1",
        )
        await projector.project(
            profile, snapshot_id=snapshot_id, projection_version="candidate-profile-v1"
        )
        await projector.project(
            profile, snapshot_id=snapshot_id, projection_version="candidate-profile-v1"
        )
        result = await connector.execute_read(
            "CYPHER 25 MATCH (c:Candidate {telegramId:$telegramId}) RETURN count(c) AS candidates, count { (c)-[:HAS_EXPERIENCE_IN]->(:Role) } AS roles",
            {"telegramId": telegram_id},
        )
        assert result.records[0]["candidates"] == 1
        assert result.records[0]["roles"] == 1
        embedding_result = await connector.execute_read(
            "CYPHER 25 MATCH (c:Candidate {telegramId:$telegramId})-[:HAS_EXPERIENCE_IN]->(r:Role) "
            "MATCH (c)-[:HAS_PROJECT_EXP]->(p:Project) "
            "RETURN size(r.embedding) AS roleDimensions, r.embeddingModel AS roleModel, "
            "size(p.embedding) AS projectDimensions, p.embeddingModel AS projectModel LIMIT 1",
            {"telegramId": telegram_id},
        )
        embedding_record = embedding_result.records[0]
        assert embedding_record["roleDimensions"] == 1536
        assert embedding_record["projectDimensions"] == 1536
        assert embedding_record["roleModel"] == "text-embedding-3-small"
        assert embedding_record["projectModel"] == "text-embedding-3-small"
        index_result = await connector.execute_read(
            "CYPHER 25 SHOW VECTOR INDEXES YIELD name,state,options "
            "WHERE name IN ['role_embedding_vector_idx','project_embedding_vector_idx'] "
            "RETURN name,state,options"
        )
        assert {record["name"] for record in index_result.records} == {
            "role_embedding_vector_idx",
            "project_embedding_vector_idx",
        }
        assert all(record["state"] == "ONLINE" for record in index_result.records)
        assert all(
            record["options"]["indexConfig"]["vector.dimensions"] == 1536
            for record in index_result.records
        )
        semantic_query = SemanticQuery(
            signalId="role-semantic",
            target="role",
            query="synthetic engineering",
            sourceText="synthetic engineering",
            strength="preferred",
            weight=1,
        )
        repository = CandidateMatchRepository(connector, candidate_set_limit=100)
        explained = await repository.explain(
            vector, embedding_model="text-embedding-3-small"
        )
        assert set(explained) == {
            "eligible",
            "facts",
            "exact_role",
            "exact_project",
            "ann_role",
            "ann_project",
        }
        exact_scores = await repository.semantic_scores(
            semantic_query,
            vector,
            [str(candidate_id)],
            embedding_model="text-embedding-3-small",
            embedding_dimensions=1536,
            exact=True,
            ann_top_k=10,
            result_limit=100,
        )
        ann_scores = await repository.semantic_scores(
            semantic_query,
            vector,
            [str(candidate_id)],
            embedding_model="text-embedding-3-small",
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
        projector = CandidateGraphProjector(connector, settings, get_default_alias_resolver())
        candidate_ids = []
        for skill_name in ("JS", "JavaScript"):
            payload = minimal_payload()
            payload["skills"][0]["name"] = skill_name
            payload["locations"][0] = {
                "local_id": "location-1",
                "city": "Addis Ababa",
                "region": "Addis Ababa",
                "country_code": "ET",
            }
            candidate_id, document_id = uuid4(), uuid4()
            candidate_ids.append(str(candidate_id))
            profile = ParsedProfile.from_llm(
                LLMProfile.model_validate(payload),
                candidate_id=candidate_id,
                telegram_id=candidate_id.int % 8_000_000_000_000_000_000,
                document_id=document_id,
            )
            await projector.project(profile, snapshot_id=uuid4(), projection_version="candidate-profile-v1")
        alias_count = await connector.execute_read(
            "CYPHER 25 MATCH (skill:Skill {canonicalKey:$key}) RETURN count(skill) AS count LIMIT 1",
            {"key": "skill:javascript"},
        )
        assert alias_count.records[0]["count"] == 1
        alias_properties = await connector.execute_read(
            "CYPHER 25 MATCH (skill:Skill {canonicalKey:$key}) "
            "RETURN skill.aliases AS aliases,skill.normalizedAliases AS normalizedAliases LIMIT 1",
            {"key": "skill:javascript"},
        )
        assert alias_properties.records[0]["aliases"] == ["JS"]
        assert alias_properties.records[0]["normalizedAliases"] == ["js"]

        suffix = uuid4().hex
        novel_canonical = f"Quantum Flux {suffix}"
        observations = [f"QFlux {suffix}", f"QuantumFlux SDK {suffix}"]
        novel_key = "skill:" + novel_canonical.lower().replace(" ", "-")
        for observed in observations:
            payload = minimal_payload()
            payload["skills"][0].update(
                {
                    "name": observed,
                    "canonicalName": novel_canonical,
                    "observedValue": observed,
                    "extractionConfidence": 0.97,
                }
            )
            candidate_id, document_id = uuid4(), uuid4()
            profile = ParsedProfile.from_llm(
                LLMProfile.model_validate(payload),
                candidate_id=candidate_id,
                telegram_id=candidate_id.int % 8_000_000_000_000_000_000,
                document_id=document_id,
            )
            await projector.project(
                profile, snapshot_id=uuid4(), projection_version="candidate-profile-v1"
            )
        novel = await connector.execute_read(
            "CYPHER 25 MATCH (skill:Skill {canonicalKey:$key}) "
            "RETURN count(skill) AS count,skill.aliases AS aliases,skill.normalizedAliases AS normalizedAliases LIMIT 1",
            {"key": novel_key},
        )
        assert novel.records[0]["count"] == 1
        assert novel.records[0]["aliases"] == observations
        assert novel.records[0]["normalizedAliases"] == [value.lower() for value in observations]

        raw = RawSearchIntent.model_validate(
            {
                "schemaVersion": SEARCH_INTENT_SCHEMA_VERSION,
                "requirements": [
                    {
                        "requirementType": "skill",
                        "rawValue": "JS",
                        "sourceText": "JavaScript required",
                        "strength": "preferred",
                        "extractionConfidence": 1,
                        "requestedWeight": 1,
                    }
                ],
                "semanticRequirements": [],
                "unsupportedRequirements": [],
            }
        )
        plan = compile_search_plan(SearchIntentResolver(get_default_alias_resolver()).resolve(raw))
        repository = CandidateMatchRepository(connector, candidate_set_limit=10_000)
        shared_alias = f"ambiguous-{uuid4().hex}"
        await connector.execute_write(
            "CYPHER 25 CREATE (:Skill {skillId:$one,canonicalKey:$oneKey,name:'One',normalizedName:'one',aliases:[$alias],normalizedAliases:[$alias]}) "
            "CREATE (:Skill {skillId:$two,canonicalKey:$twoKey,name:'Two',normalizedName:'two',aliases:[$alias],normalizedAliases:[$alias]})",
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
        assert [item.model_dump() for item in first] == [item.model_dump() for item in second]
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
                profile = ParsedProfile.from_llm(
                    LLMProfile.model_validate(payload),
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
        assert fuzzy["score"] > fuzzy["threshold"] == 0.75
        assert any(
            item["value"] == base.lower() and item["score"] == fuzzy["score"]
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
            "CYPHER 25 CREATE (s:Skill {name:$skill,normalizedName:toLower($skill),canonicalKey:$skill,skillId:$skill}) "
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
                        "requirementType": "role_meaning",
                        "query": "engineering",
                        "sourceText": "engineering",
                        "strength": "preferred",
                        "extractionConfidence": 1,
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
