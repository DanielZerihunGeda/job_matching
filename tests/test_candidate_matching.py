"""Alias-aware intent, planning, scoring, Cypher, and API contract tests."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from job_matching.core.config import LLMSettings, Settings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.main import create_app
from job_matching.observability import safe_event
from job_matching.repositories.matching import (
    ANN_PROJECT_SEMANTIC_QUERY,
    EXACT_PROJECT_SEMANTIC_QUERY,
    CANDIDATE_FACTS_QUERY,
    ELIGIBLE_CANDIDATES_QUERY,
    CandidateFacts,
    CandidateMatchRepository,
)
from job_matching.schemas.matching import (
    ExperienceRequirement,
    PlanSignal,
    RawSearchIntent,
    SearchPlan,
    SemanticQuery,
)
from job_matching.services.aliases import (
    AliasCatalog,
    AliasResolver,
    canonical_key,
    get_default_alias_resolver,
    normalized_aliases,
)
from job_matching.services.matching import CandidateMatchingService
from job_matching.services.parsing import LLMResult, openai_structured_output_schema
from job_matching.services.projection import CandidateGraphProjector
from job_matching.services.search_extraction import (
    SEARCH_INTENT_SCHEMA_VERSION,
    SearchIntentExtractionService,
)
from job_matching.services.search_intent import (
    SearchIntentResolver,
    compile_search_plan,
)


def raw_intent(requirements: list[dict] | None = None, semantic: list[dict] | None = None) -> RawSearchIntent:
    return RawSearchIntent.model_validate(
        {
            "schemaVersion": SEARCH_INTENT_SCHEMA_VERSION,
            "requirements": requirements or [],
            "semanticRequirements": semantic or [],
            "unsupportedRequirements": [],
        }
    )


def text_requirement(kind: str, value: str, strength: str = "preferred") -> dict:
    return {
        "requirementType": kind,
        "rawValue": value,
        "sourceText": f"requires {kind}",
        "strength": strength,
        "requestedWeight": None,
    }


def test_canonical_keys_and_alias_arrays_do_not_depend_on_catalog_membership() -> None:
    assert canonical_key("skill", "Quantum Flux SDK") == "skill:quantum-flux-sdk"
    aliases, normalized = normalized_aliases(
        "Quantum Flux SDK", ["QFlux", "qflux", "Quantum Flux SDK", " QF "]
    )
    assert aliases == ["QF", "QFlux"]
    assert normalized == ["qf", "qflux"]


class AliasLookupConnector:
    def __init__(self, records: list[dict]) -> None:
        self.records = records

    async def execute_read(self, query: str, parameters=None):
        del query, parameters
        return SimpleNamespace(records=self.records)


@pytest.mark.asyncio
async def test_jd_aliases_and_misspellings_resolve_from_graph_properties() -> None:
    repository = CandidateMatchRepository(AliasLookupConnector([
        {"canonicalKey": "skill:javascript", "name": "JavaScript", "aliases": ["js", "ecmascript"]}
    ]), candidate_set_limit=10)
    alias = await repository.resolve_alias("skill", "JS", "JavaScript")
    misspelling = await repository.resolve_alias("skill", "javascrip")
    assert (alias.canonical_key, alias.method) == ("skill:javascript", "alias")
    assert (misspelling.canonical_key, misspelling.method) == ("skill:javascript", "levenshtein")


@pytest.mark.asyncio
async def test_ambiguous_graph_alias_is_not_silently_resolved() -> None:
    repository = CandidateMatchRepository(AliasLookupConnector([
        {"canonicalKey": "skill:one", "name": "One", "aliases": ["shared"]},
        {"canonicalKey": "skill:two", "name": "Two", "aliases": ["shared"]},
    ]), candidate_set_limit=10)
    result = await repository.resolve_alias("skill", "shared")
    assert result.status == "ambiguous"
    assert result.candidates == ["skill:one", "skill:two"]


def test_default_catalog_resolves_representative_aliases_for_every_populated_domain() -> None:
    resolver = get_default_alias_resolver()
    cases = {
        "skill": ("JS", "JavaScript"),
        "certification": ("AWS SAA", "AWS Certified Solutions Architect - Associate (SAA-C03)"),
        "certification_issuer": ("AWS", "Amazon Web Services"),
        "language": ("አማርኛ", "Amharic"),
        "country": ("United States of America", "United States"),
        "city": ("Addis", "Addis Ababa"),
        "role_title": ("SWE", "Software Engineer"),
        "industry": ("fintech", "Financial Services"),
        "employment_type": ("FTE", "full-time"),
        "proficiency": ("C1", "fluent"),
    }
    for domain, (value, expected) in cases.items():
        result = resolver.resolve(domain, value)
        assert result.status == "resolved"
        assert result.canonical_display == expected
        assert result.original_value == value
    assert resolver.resolve("language", "eng").method == "authoritative_code"
    assert resolver.resolve("skill", "JavaScript").method == "canonical"
    assert {item.fuzzy_threshold for item in resolver.catalog.domains.values()} == {0.85}


def test_catalog_rejects_undeclared_duplicate_alias_and_accepts_explicit_ambiguity() -> None:
    path = __import__("importlib.resources").resources.files("job_matching.resources").joinpath("alias_catalog.v2.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    duplicate = {"key": "skill:javascript-alt", "display": "ECMAScript", "aliases": ["js"], "codes": []}
    payload["domains"]["skill"]["entries"].append(duplicate)
    with pytest.raises(ValidationError, match="explicitly ambiguous"):
        AliasCatalog.model_validate(payload)
    payload["domains"]["skill"]["ambiguousAliases"]["js"] = ["skill:javascript", "skill:javascript-alt"]
    catalog = AliasCatalog.model_validate(payload)
    assert AliasResolver(catalog).resolve("skill", "js").status == "ambiguous"


def test_component_context_and_certification_version_are_preserved() -> None:
    resolver = get_default_alias_resolver()
    city = resolver.resolve("city", "Finfinne", context={"countryCode": "ET"})
    current = resolver.resolve("certification", "SAA-C03")
    previous = resolver.resolve("certification", "SAA-C02")
    assert city.metadata == {"entityType": "city", "countryCode": "ET"}
    assert current.canonical_key != previous.canonical_key
    assert current.metadata["issuerKey"] == previous.metadata["issuerKey"] == "issuer:aws"
    assert current.metadata["version"] == "SAA-C03"


def test_domain_specific_levenshtein_and_non_alias_domains() -> None:
    resolver = get_default_alias_resolver()
    assert resolver.resolve("skill", "javascrip").method == "levenshtein"
    assert set(resolver.catalog.domains) == {
        "skill", "certification", "certification_issuer", "language", "country",
        "city", "role_title", "industry", "employment_type",
        "proficiency", "organization",
    }
    for forbidden in ("candidate_name", "email", "phone", "candidate_id", "credential_id", "url"):
        assert forbidden not in resolver.catalog.domains
    assert resolver.resolve("organization","Upwork").status=="resolved"


def test_raw_intent_is_strict_and_bounded() -> None:
    with pytest.raises(ValidationError):
        RawSearchIntent.model_validate({"schemaVersion": SEARCH_INTENT_SCHEMA_VERSION, "requirements": [], "semanticRequirements": [], "unsupportedRequirements": [], "extra": True})
    with pytest.raises(ValidationError):
        raw_intent([text_requirement("skill", "x" * 257)])


def test_provider_schema_uses_supported_union_shape_without_discriminator() -> None:
    schema = openai_structured_output_schema(RawSearchIntent.model_json_schema())
    serialized = json.dumps(schema)
    assert '"discriminator"' not in serialized
    assert '"oneOf"' not in serialized
    assert '"anyOf"' in serialized


def test_unresolved_mandatory_stays_mandatory_and_noisy_requirements_are_scoring() -> None:
    intent = raw_intent(
        [
            text_requirement("skill", "Uncatalogued Quantum Skill", "mandatory"),
            text_requirement("skill", "K8s", "mandatory"),
            text_requirement("country", "USA", "mandatory"),
        ]
    )
    resolved = SearchIntentResolver(get_default_alias_resolver()).resolve(intent)
    plan = compile_search_plan(resolved)
    assert resolved.unresolved_mandatory_requirements[0].strength == "mandatory"
    assert plan.complete is False
    assert [item.requirement_type for item in plan.hard_constraints] == ["country"]
    assert [item.requirement_type for item in plan.structured_signals] == ["skill"]


class SequenceSearchLLM:
    def __init__(self, payloads: list[dict]) -> None:
        self.payloads = payloads
        self.categories: list[tuple[str, ...]] = []

    async def extract(self, job_description, schema, validation_categories):
        del job_description, schema
        self.categories.append(validation_categories)
        return LLMResult(self.payloads.pop(0))


@pytest.mark.asyncio
async def test_search_extraction_retries_once_with_safe_categories() -> None:
    valid = raw_intent([text_requirement("skill", "JS")]).model_dump(by_alias=True)
    provider = SequenceSearchLLM(
        [{"schemaVersion": SEARCH_INTENT_SCHEMA_VERSION, "extra": True}, valid]
    )
    service = SearchIntentExtractionService(LLMSettings(validation_retries=1), provider)
    result = await service.extract("Need JS")
    assert result.requirements[0].raw_value == "JS"
    assert len(provider.categories) == 2
    assert all("Need JS" not in category for values in provider.categories for category in values)


@pytest.mark.asyncio
async def test_search_extraction_maps_exhausted_validation_to_stable_error() -> None:
    provider = SequenceSearchLLM([{}, {}])
    service = SearchIntentExtractionService(LLMSettings(validation_retries=1), provider)
    with pytest.raises(IngestionError) as caught:
        await service.extract("JD")
    assert caught.value.code == ErrorCode.LLM_INVALID_OUTPUT
    assert len(provider.categories) == 2


def facts(candidate_id: str, *, skills=None, roles=None) -> CandidateFacts:
    return CandidateFacts(candidate_id, skills or [], [], [], [], roles or [], [])


def test_missing_noisy_facts_do_not_exclude_and_sorting_is_stable() -> None:
    signal = PlanSignal(signalId="structured-000", requirementType="skill", canonicalKey="skill:javascript", canonicalValue="JavaScript", strength="preferred", weight=1, sourceText="JS")
    plan = SearchPlan(planVersion="v1", intentSchemaVersion="v1", aliasCatalogVersion="v1", normalizerVersion="v1", complete=True, hardConstraints=[], structuredSignals=[signal], semanticQueries=[], unresolvedMandatoryRequirements=[])
    service = object.__new__(CandidateMatchingService)
    result = service._score(plan, [facts("b"), facts("a")], {}, 0)
    assert [item.candidate_id for item in result] == ["a", "b"]
    assert all(item.final_score == 0 and item.evidence_coverage == 0 for item in result)


def test_score_normalization_coverage_and_semantic_tie_breaking() -> None:
    semantic_query = SemanticQuery(signalId="semantic-000", query="systems", strength="preferred", weight=1, sourceText="systems")
    plan = SearchPlan(planVersion="v1", intentSchemaVersion="v1", aliasCatalogVersion="v1", normalizerVersion="v1", complete=True, hardConstraints=[], structuredSignals=[], semanticQueries=[semantic_query], unresolvedMandatoryRequirements=[])
    service = object.__new__(CandidateMatchingService)
    result = service._score(plan, [facts("b"), facts("a")], {"semantic-000": {"a": 0.8, "b": 0.8}}, 0)
    assert [item.candidate_id for item in result] == ["a", "b"]
    assert result[0].final_score == 0.8
    assert result[0].evidence_coverage == 1


class FakeConnector:
    def __init__(self, records) -> None:
        self.records = records
        self.calls = []

    async def execute_read(self, query, parameters=None):
        self.calls.append((query, parameters or {}))
        return SimpleNamespace(records=self.records)


@pytest.mark.asyncio
async def test_semantic_repository_uses_max_per_candidate_per_criterion() -> None:
    connector = FakeConnector([
        {"candidateId": "candidate-a", "nodeId": "r1", "score": 0.6},
        {"candidateId": "candidate-a", "nodeId": "r2", "score": 0.9},
    ])
    repository = CandidateMatchRepository(connector, candidate_set_limit=10)
    query = SemanticQuery(signalId="s", query="systems", strength="preferred", weight=1, sourceText="systems")
    scores = await repository.semantic_scores(query, [1.0], ["candidate-a"], embedding_model="m", embedding_dimensions=1, exact=True, ann_top_k=5, result_limit=10)
    assert scores == {"candidate-a": 0.9}


def test_search_cypher_is_predefined_parameterized_bounded_and_read_only() -> None:
    for query in (ELIGIBLE_CANDIDATES_QUERY, CANDIDATE_FACTS_QUERY, EXACT_PROJECT_SEMANTIC_QUERY, ANN_PROJECT_SEMANTIC_QUERY):
        assert query.startswith("CYPHER 25")
        assert "$" in query
        assert "RETURN *" not in query
        assert not any(token in query.upper() for token in (" CREATE ", " MERGE ", " SET ", " DELETE ", " REMOVE "))
    assert "MATCH (candidate:Candidate)" in ELIGIBLE_CANDIDATES_QUERY
    assert "LIMIT $candidateSetLimit" in ELIGIBLE_CANDIDATES_QUERY


def test_projection_and_search_share_the_same_alias_resolver() -> None:
    resolver = get_default_alias_resolver()
    projector = CandidateGraphProjector(SimpleNamespace(), Settings().neo4j, resolver)
    search = SearchIntentResolver(resolver)
    assert projector.aliases is search.aliases


class FakeMatchingService:
    async def match(self, payload):
        del payload
        return {
            "intentSchemaVersion": "v1",
            "searchPlanVersion": "v1",
            "aliasCatalogVersion": "v1",
            "normalizerVersion": "v1",
            "planComplete": True,
            "provisional": False,
            "unresolvedMandatoryRequirements": [],
            "matches": [],
        }


class FailingMatchingService:
    def __init__(self, code: ErrorCode, retryable: bool) -> None:
        self.code = code
        self.retryable = retryable

    async def match(self, payload):
        del payload
        raise IngestionError(self.code, self.retryable, "internal-provider-detail")


@pytest.mark.asyncio
async def test_candidate_match_endpoint_requires_auth_and_filters_response() -> None:
    app = create_app(Settings(environment="testing", service_credential="secret"), candidate_matching_service=FakeMatchingService())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.post("/api/v1/candidate-matches", json={"jobDescription": "Need JS", "scoreThreshold": 0, "resultLimit": 10})
        valid = await client.post("/api/v1/candidate-matches", headers={"Authorization": "Bearer secret"}, json={"jobDescription": "Need JS", "scoreThreshold": 0, "resultLimit": 10})
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"
    assert valid.status_code == 200
    assert "Need JS" not in valid.text
    assert "email" not in valid.text.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "retryable", "status"),
    [
        (ErrorCode.LLM_INVALID_OUTPUT, False, 422),
        (ErrorCode.LLM_SCHEMA_REJECTED, False, 502),
        (ErrorCode.LLM_REQUEST_REJECTED, False, 502),
        (ErrorCode.LLM_UNAVAILABLE, True, 503),
        (ErrorCode.EMBEDDING_UNAVAILABLE, True, 503),
        (ErrorCode.NEO4J_UNAVAILABLE, True, 503),
        (ErrorCode.VECTOR_INDEX_INCOMPATIBLE, True, 503),
    ],
)
async def test_candidate_match_public_error_mapping_is_stable_and_safe(
    code: ErrorCode, retryable: bool, status: int
) -> None:
    app = create_app(
        Settings(environment="testing", service_credential="secret"),
        candidate_matching_service=FailingMatchingService(code, retryable),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/candidate-matches",
            headers={"Authorization": "Bearer secret"},
            json={"jobDescription": "sensitive JD text", "scoreThreshold": 0, "resultLimit": 10},
        )
    assert response.status_code == status
    assert response.json()["error"]["code"] == code.value
    assert "sensitive JD text" not in response.text
    assert "internal-provider-detail" not in response.text


def test_search_observability_allowlist_drops_sensitive_content() -> None:
    event = safe_event(
        {
            "eventType": "candidate_match",
            "jobDescription": "private JD",
            "sourceText": "private source",
            "embedding": [0.1],
            "candidatePoolSize": 3,
            "resolutionStatusCounts": {"resolved": 2, "unresolved": 1},
        }
    )
    assert event == {
        "eventType": "candidate_match",
        "candidatePoolSize": 3,
        "resolutionStatusCounts": {"resolved": 2, "unresolved": 1},
    }


def test_numeric_experience_contract_is_typed_not_unbounded_dict() -> None:
    requirement = ExperienceRequirement.model_validate({
        "requirementType": "experience",
        "rawValue": {"minimumYears": 4, "maximumYears": 8},
        "sourceText": "4-8 years",
        "strength": "preferred",
        "requestedWeight": 1,
    })
    assert requirement.raw_value.minimum_years == 4
    with pytest.raises(ValidationError):
        ExperienceRequirement.model_validate({**requirement.model_dump(by_alias=True), "rawValue": {"minimumYears": 4, "mystery": True}})


@pytest.mark.parametrize("engagement",["full-time","contract","part-time","self-employed","freelance","internship"])
async def test_any_period_can_satisfy_an_engagement_requirement(engagement):
    raw = raw_intent([text_requirement("employment_type", engagement)])
    resolver = SearchIntentResolver(get_default_alias_resolver())
    plan = compile_search_plan(resolver.resolve(raw))
    service = object.__new__(CandidateMatchingService)
    result = service._score(
        plan, [facts("a", roles=[{"engagementTypes": ["contract", engagement]}])], {}, 0
    )
    assert result[0].final_score == 1


async def test_search_reports_configured_normalizer_version():
    from job_matching.core.config import Neo4jSettings

    graph = Neo4jSettings(levenshtein_threshold=0.95, project_cosine_threshold=0.9)
    repository = CandidateMatchRepository(
        AliasLookupConnector([]), candidate_set_limit=5, settings=graph
    )
    decision = await repository.resolve_alias("skill", "JS")
    resolver = SearchIntentResolver(
        get_default_alias_resolver(), normalizer_version=graph.normalizer_version
    )
    plan = compile_search_plan(
        resolver.resolve_with_alias_resolutions(
            raw_intent([text_requirement("skill", "JS")]), {0: decision}
        )
    )
    assert (
        decision.normalizer_version
        == plan.normalizer_version
        == graph.normalizer_version
    )


@pytest.mark.asyncio
async def test_country_code_resolves_through_catalog_without_stored_aliases() -> None:
    repository = CandidateMatchRepository(AliasLookupConnector([
        {"canonicalKey": "country:et", "name": "Ethiopia", "aliases": []}
    ]), candidate_set_limit=10)
    result = await repository.resolve_alias("country", "ET")
    assert (result.canonical_key, result.method) == ("country:et", "alias")


def test_role_meaning_is_not_a_search_requirement() -> None:
    with pytest.raises(ValueError):
        raw_intent([], [{"requirementType": "role_meaning", "query": "engineering",
                         "sourceText": "engineering", "strength": "preferred"}])
