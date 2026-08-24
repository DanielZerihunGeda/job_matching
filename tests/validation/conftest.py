"""Pytest fixtures for parsing-completeness validation tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from job_matching.core.config import LLMSettings
from job_matching.services.parsing import ResumeParsingService

# Make the fixture generator importable (sibling package)
FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "candidate_ingestion"
if str(FIXTURE_DIR) not in sys.path:
    sys.path.insert(0, str(FIXTURE_DIR))


@pytest.fixture
def parsing_service() -> ResumeParsingService:
    """ResumeParsingService with LLM settings (provider injected by test)."""
    return ResumeParsingService(LLMSettings(), provider=object())  # placeholder, replaced by test
