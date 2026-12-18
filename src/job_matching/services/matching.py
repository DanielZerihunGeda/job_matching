"""Deterministic orchestration and score aggregation for candidate matching."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol

from neo4j.exceptions import (
    Neo4jError,
    ServiceUnavailable,
    SessionExpired,
    TransientError,
)

from job_matching.core.config import EmbeddingSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.observability import enrich_event, metrics
from job_matching.repositories.matching import CandidateFacts
from job_matching.schemas.matching import (
    CandidateMatch,
    CandidateMatchRequest,
    CandidateMatchResponse,
    PlanSignal,
    SearchPlan,
    SignalScore,
    TextRequirement,
)
from job_matching.services.embeddings import EmbeddingProvider
from job_matching.services.normalization import levenshtein_similarity, normalize_text
from job_matching.services.search_extraction import SearchIntentExtractionService
from job_matching.services.search_intent import (
    SearchIntentResolver,
    compile_search_plan,
)


class SearchRepository(Protocol):
    async def eligible_candidate_ids(self, hard: list[PlanSignal]) -> list[str]: ...
    async def candidate_facts(self, candidate_ids: list[str]) -> list[CandidateFacts]: ...
    async def semantic_scores(self, query, embedding, candidate_ids, **kwargs) -> dict[str, float]: ...
    async def ensure_vector_indexes(self, dimensions: int) -> None: ...


@dataclass(frozen=True, slots=True)
class MatchingLimits:
    exact_semantic_candidate_limit: int = 200
    ann_overfetch: int = 10
    semantic_result_limit: int = 20_000


class CandidateMatchingService:
    def __init__(
        self,
        extractor: SearchIntentExtractionService,
        resolver: SearchIntentResolver,
        repository: SearchRepository,
        embedding_provider: EmbeddingProvider,
        embedding_settings: EmbeddingSettings,
        limits: MatchingLimits | None = None,
    ) -> None:
        self.extractor = extractor
        self.resolver = resolver
        self.repository = repository
        self.embedding_provider = embedding_provider
        self.embedding_settings = embedding_settings
        self.limits = limits or MatchingLimits()

    async def match(self, request: CandidateMatchRequest) -> CandidateMatchResponse:
        started = time.perf_counter()
        stage = time.perf_counter()
        try:
            raw = await self.extractor.extract(request.job_description)
        except IngestionError:
            metrics.increment("candidate_match_requests_total", outcome="error")
            raise
        extraction_seconds = time.perf_counter() - stage
        stage = time.perf_counter()
        resolve_alias = getattr(self.repository, "resolve_alias", None)
        if resolve_alias is None:
            resolved = self.resolver.resolve(raw)
        else:
            decisions = {
                index: await resolve_alias(
                    item.requirement_type, item.observed_value, item.canonical_name
                )
                for index, item in enumerate(raw.requirements)
                if isinstance(item, TextRequirement)
            }
            resolved = self.resolver.resolve_with_alias_resolutions(raw, decisions)
        plan = compile_search_plan(resolved)
        resolution_seconds = time.perf_counter() - stage
        stage = time.perf_counter()
        try:
            candidate_ids = await self.repository.eligible_candidate_ids(plan.hard_constraints)
            facts = await self.repository.candidate_facts(candidate_ids)
        except IngestionError:
            raise
        except (ServiceUnavailable, SessionExpired, TransientError, Neo4jError, TimeoutError) as exc:
            raise IngestionError(ErrorCode.NEO4J_UNAVAILABLE, True, type(exc).__name__) from exc
        retrieval_seconds = time.perf_counter() - stage
        stage = time.perf_counter()
        semantic = await self._semantic(plan, candidate_ids)
        matches = self._score(plan, facts, semantic, request.score_threshold)
        matches = matches[: request.result_limit]
        scoring_seconds = time.perf_counter() - stage
        status_counts = {"resolved": 0, "ambiguous": 0, "unresolved": 0}
        method_counts: dict[str, int] = {}
        for item in resolved.requirements:
            status_counts[item.resolution_status] += 1
            method_counts[item.resolution_method] = method_counts.get(item.resolution_method, 0) + 1
        enrich_event(
            searchPlanVersion=plan.plan_version,
            schemaVersion=plan.intent_schema_version,
            aliasCatalogVersion=plan.alias_catalog_version,
            requirementCounts={"structured": len(raw.requirements), "semantic": len(raw.semantic_requirements), "unsupported": len(raw.unsupported_requirements)},
            resolutionStatusCounts=status_counts,
            resolutionMethodCounts=method_counts,
            candidatePoolSize=len(candidate_ids),
            semanticPath="exact" if len(candidate_ids) <= self.limits.exact_semantic_candidate_limit else "ann",
            returnedMatchCount=len(matches),
            extractionDurationMs=round(extraction_seconds * 1000, 3),
            resolutionDurationMs=round(resolution_seconds * 1000, 3),
            neo4jDurationMs=round(retrieval_seconds * 1000, 3),
            scoringDurationMs=round(scoring_seconds * 1000, 3),
        )
        metrics.observe("candidate_match_duration_seconds", time.perf_counter() - started, outcome="success")
        metrics.gauge("candidate_match_pool_size", len(candidate_ids))
        metrics.increment("candidate_match_requests_total", outcome="success")
        return CandidateMatchResponse(
            intent_schema_version=plan.intent_schema_version,
            search_plan_version=plan.plan_version,
            alias_catalog_version=plan.alias_catalog_version,
            normalizer_version=plan.normalizer_version,
            plan_complete=plan.complete,
            provisional=not plan.complete,
            unresolved_mandatory_requirements=plan.unresolved_mandatory_requirements,
            matches=matches,
        )

    async def _semantic(self, plan: SearchPlan, candidate_ids: list[str]) -> dict[str, dict[str, float]]:
        if not plan.semantic_queries or not candidate_ids:
            return {}
        await self.repository.ensure_vector_indexes(self.embedding_settings.dimensions)
        embeddings = await self.embedding_provider.embed([item.query for item in plan.semantic_queries])
        if len(embeddings) != len(plan.semantic_queries):
            raise IngestionError(ErrorCode.EMBEDDING_INVALID_RESPONSE, True, "result_count")
        exact = len(candidate_ids) <= self.limits.exact_semantic_candidate_limit
        result: dict[str, dict[str, float]] = {}
        for query, embedding in zip(plan.semantic_queries, embeddings, strict=True):
            if len(embedding) != self.embedding_settings.dimensions:
                raise IngestionError(ErrorCode.EMBEDDING_CONFIGURATION_INVALID, False, "dimension_mismatch")
            scores = await self.repository.semantic_scores(
                query,
                embedding,
                candidate_ids,
                embedding_model=self.embedding_settings.model,
                embedding_dimensions=self.embedding_settings.dimensions,
                exact=exact,
                ann_top_k=min(self.limits.semantic_result_limit, max(1, len(candidate_ids) * self.limits.ann_overfetch)),
                result_limit=self.limits.semantic_result_limit,
            )
            result[query.signal_id] = scores
        return result

    def _score(self, plan: SearchPlan, facts: list[CandidateFacts], semantic: dict[str, dict[str, float]], threshold: float) -> list[CandidateMatch]:
        matches: list[CandidateMatch] = []
        total_weight = sum(item.weight for item in plan.structured_signals) + sum(item.weight for item in plan.semantic_queries)
        for candidate in facts:
            structured_scores = [self._structured_score(signal, candidate) for signal in plan.structured_signals]
            semantic_scores = [
                SignalScore(
                    signal_id=query.signal_id,
                    category="semantic",
                    score=semantic.get(query.signal_id, {}).get(candidate.candidate_id, 0),
                    evidence_present=candidate.candidate_id in semantic.get(query.signal_id, {}),
                    match_method="exact_cosine_max" if candidate.candidate_id in semantic.get(query.signal_id, {}) else "missing",
                )
                for query in plan.semantic_queries
            ]
            weighted_score = sum(item.score * signal.weight for item, signal in zip(structured_scores, plan.structured_signals, strict=True))
            weighted_score += sum(item.score * query.weight for item, query in zip(semantic_scores, plan.semantic_queries, strict=True))
            covered_weight = sum(signal.weight for item, signal in zip(structured_scores, plan.structured_signals, strict=True) if item.evidence_present)
            covered_weight += sum(query.weight for item, query in zip(semantic_scores, plan.semantic_queries, strict=True) if item.evidence_present)
            final = max(0.0, min(1.0, weighted_score / total_weight if total_weight else 0.0))
            coverage = max(0.0, min(1.0, covered_weight / total_weight if total_weight else 0.0))
            if final < threshold:
                continue
            summary = [f"{item.signal_id}:{item.match_method}" for item in (*structured_scores, *semantic_scores) if item.evidence_present][:20]
            matches.append(CandidateMatch(candidate_id=candidate.candidate_id, final_score=round(final, 6), evidence_coverage=round(coverage, 6), structured_signals=structured_scores, semantic_signals=semantic_scores, match_summary=summary))
        return sorted(matches, key=lambda item: (-item.final_score, -item.evidence_coverage, item.candidate_id))

    @staticmethod
    def _structured_score(signal: PlanSignal, facts: CandidateFacts) -> SignalScore:
        kind = signal.requirement_type
        score = 0.0
        present = False
        method = "missing"
        if kind == "skill":
            present = bool(facts.skills)
            score = max((1.0 if item.get("key") == signal.canonical_key else 0.0 for item in facts.skills), default=0)
            method = "canonical_key"
        elif kind == "language":
            present = bool(facts.languages)
            score = max((1.0 if item.get("key") == signal.canonical_key else 0.0 for item in facts.languages), default=0)
            method = "canonical_key"
        elif kind in {"certification", "certification_issuer"}:
            present = bool(facts.certifications)
            key_name = "key" if kind == "certification" else "issuerKey"
            score = max((1.0 if item.get(key_name) == signal.canonical_key else 0.0 for item in facts.certifications), default=0)
            method = "canonical_key"
        elif kind in {"country", "region", "city", "location"}:
            present = bool(facts.locations)
            components = signal.canonical_components
            def location_match(item):
                requested = {
                    "cityKey": signal.canonical_key if kind == "city" else components.city_key if components else None,
                    "regionKey": signal.canonical_key if kind == "region" else components.region_key if components else None,
                    "countryKey": signal.canonical_key if kind == "country" else components.country_key if components else None,
                }
                return all(value is None or item.get(key) == value for key, value in requested.items())
            score = 1.0 if any(location_match(item) for item in facts.locations) else 0.0
            method = "component_exact"
        elif kind == "role_title":
            present = bool(facts.roles)
            score = max((1.0 if item.get("titleKey") == signal.canonical_key else levenshtein_similarity(normalize_text(signal.canonical_value), str(item.get("normalizedTitle") or "")) for item in facts.roles), default=0)
            method = "canonical_or_levenshtein"
        elif kind == "employment_type":
            present = bool(facts.roles)
            score = max((1.0 if item.get("employmentTypeKey") == signal.canonical_key else 0.0 for item in facts.roles), default=0)
            method = "canonical_key"
        elif kind == "industry":
            present = bool(facts.industries)
            score = max((1.0 if item.get("industryKey") == signal.canonical_key else 0.0 for item in facts.industries), default=0)
            method = "canonical_key"
        elif kind == "experience":
            tenures = [float(item["tenureYears"]) for item in facts.roles if item.get("tenureYears") is not None]
            present = bool(tenures)
            minimum = signal.canonical_components.minimum_years if signal.canonical_components else 0
            score = min(1.0, sum(tenures) / minimum) if minimum else 1.0
            method = "range_ratio"
        elif kind == "proficiency":
            evidence = facts.skills + facts.languages
            present = bool(evidence)
            score = max((1.0 if item.get("proficiencyKey") == signal.canonical_key else 0.0 for item in evidence), default=0)
            method = "canonical_key"
        return SignalScore(signal_id=signal.signal_id, category="structured", score=max(0.0, min(1.0, score)), evidence_present=present, match_method=method if present else "missing")


__all__ = ["CandidateMatchingService", "MatchingLimits", "SearchRepository"]
