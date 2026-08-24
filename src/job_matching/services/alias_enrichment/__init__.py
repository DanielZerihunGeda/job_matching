"""Offline LLM-assisted alias enrichment pipeline."""

from job_matching.services.alias_enrichment.enrichment_job import main as enrichment_main
from job_matching.services.alias_enrichment.llm_client import (
    AliasCandidateGenerator,
    GenerationResult,
    generate_candidates_all_domains,
    generate_candidates_for_domain,
    ProposedAliasesSchema,
)
from job_matching.services.alias_enrichment.validation import (
    DomainValidationReport,
    EntityValidationReport,
    ValidationResult,
    validate_all_domains,
    validate_domain,
    validate_proposed_aliases,
    GENERIC_DENYLIST,
    MIN_ALIAS_LENGTH,
)

__all__ = [
    "enrichment_main",
    "AliasCandidateGenerator",
    "GenerationResult",
    "generate_candidates_all_domains",
    "generate_candidates_for_domain",
    "ProposedAliasesSchema",
    "DomainValidationReport",
    "EntityValidationReport",
    "ValidationResult",
    "validate_all_domains",
    "validate_domain",
    "validate_proposed_aliases",
    "GENERIC_DENYLIST",
    "MIN_ALIAS_LENGTH",
]