"""Candidate-ingestion application services."""

from job_matching.services.aliases import AliasResolver, get_default_alias_resolver
from job_matching.services.embeddings import (
    EmbeddingEnrichmentService,
    OpenAICompatibleEmbeddingProvider,
)
from job_matching.services.extraction import (
    DOCXExtractor,
    ExtractionResult,
    PDFExtractor,
    extractor_for,
)
from job_matching.services.matching import CandidateMatchingService
from job_matching.services.parsing import HTTPStructuredResumeLLM, ResumeParsingService
from job_matching.services.search_extraction import SearchIntentExtractionService
from job_matching.services.search_intent import (
    SearchIntentResolver,
    compile_search_plan,
)
from job_matching.services.upload import UploadService

__all__ = [
    "DOCXExtractor",
    "ExtractionResult",
    "EmbeddingEnrichmentService",
    "HTTPStructuredResumeLLM",
    "PDFExtractor",
    "OpenAICompatibleEmbeddingProvider",
    "ResumeParsingService",
    "UploadService",
    "extractor_for",
    "AliasResolver",
    "CandidateMatchingService",
    "SearchIntentExtractionService",
    "SearchIntentResolver",
    "compile_search_plan",
    "get_default_alias_resolver",
]
