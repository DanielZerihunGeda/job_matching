"""Parsing completeness harness for the kitchen-sink fixture.

This test exercises every entity and relationship in CVExtraction / ParsedProfile
to surface silent extraction/parsing gaps. It uses a fake LLM provider that
returns the exact expected ParsedProfile, then asserts that every entity array
and link-table matches the expected counts and sets.

Run from repository root with:
    .venv/bin/python -m pytest tests/validation/test_parsing_completeness.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

import pytest

# Ensure the fixture generator (sibling package) is importable
FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "candidate_ingestion"
sys.path.insert(0, str(FIXTURE_DIR))
from generate import (  # noqa: E402
    CONTROLLED_VOCAB,
    EXPECTED_COUNTS,
    EXPECTED_PROJECT_SKILLS,
    EXPECTED_ROLE_ORGS,
    EXPECTED_ROLE_SKILLS,
    generate_comprehensive_kitchen_sink,
    kitchen_sink_extraction,
)

from job_matching.core.config import LLMSettings  # noqa: E402
from job_matching.schemas import ParsedProfile  # noqa: E402
from job_matching.schemas.extraction import (  # noqa: E402
    CVExtraction,
    to_parsed_profile,
)
from job_matching.services.extraction import (  # noqa: E402
    ExtractionSettings,
    extractor_for,
)
from job_matching.services.parsing import (  # noqa: E402
    LLMResult,
    ResumeParsingService,
)

ROOT = Path(__file__).resolve().parent.parent
PDF_PATH = ROOT / "fixtures" / "candidate_ingestion" / "valid" / "kitchen-sink.pdf"


@pytest.fixture(scope="module")
def kitchen_sink_fixture():
    """Generate the kitchen-sink PDF + expected ParsedProfile."""
    if not PDF_PATH.exists():
        generate_comprehensive_kitchen_sink()
    return {
        "pdf_path": PDF_PATH,
        "expected_profile": kitchen_sink_extraction(),
    }


class KitchenSinkProvider:
    """Fake LLM provider returning the exact expected profile payload."""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.feedback: list[tuple[str, ...]] = []

    async def parse(
        self,
        trusted_text: str,
        schema: dict,
        validation_categories: tuple[str, ...],
    ) -> LLMResult:
        self.feedback.append(validation_categories)
        return LLMResult(self.payload, "kitchen-sink-fake-id", 100, 200)


def _extract_text(pdf_path: Path) -> str:
    extractor = extractor_for("PDF", ExtractionSettings())
    result = extractor.extract(pdf_path.read_bytes())
    return result.trusted_text


@pytest.mark.asyncio
async def test_parsing_completeness(parsing_service, kitchen_sink_fixture):
    """Assert EVERY entity array and link-table matches expected in one parse pass."""
    pdf_path = kitchen_sink_fixture["pdf_path"]
    trusted_text = _extract_text(pdf_path)

    provider = KitchenSinkProvider(kitchen_sink_fixture["expected_profile"])
    service = ResumeParsingService(LLMSettings(), provider=provider)
    result = await service.parse(
        trusted_text=trusted_text,
        candidate_id=uuid4(),
        telegram_id=999000001,
        document_id=uuid4(),
    )

    parsed: ParsedProfile = result.profile

    # 1. Schema version matches settings
    assert parsed.schema_version == service.settings.schema_version

    # 2. Entity counts
    assert len(parsed.candidate.model_dump()) >= 1  # candidate always present
    assert len(parsed.roles) == EXPECTED_COUNTS["roles"] == 5
    assert len(parsed.organizations) == EXPECTED_COUNTS["organizations"] == 4
    assert len(parsed.projects) == EXPECTED_COUNTS["projects"] == 6
    assert len(parsed.skills) == EXPECTED_COUNTS["skills"] == 25
    assert len(parsed.languages) == EXPECTED_COUNTS["languages"] == 2
    assert len(parsed.locations) == EXPECTED_COUNTS["locations"] == 1
    assert len(parsed.certifications) == EXPECTED_COUNTS["certifications"] == 4

    # 3. Link-table counts
    assert len(parsed.candidate_roles) == EXPECTED_COUNTS["candidate_roles"] == 5
    assert len(parsed.role_organizations) == EXPECTED_COUNTS["role_organizations"] == 5
    assert len(parsed.candidate_skills) == EXPECTED_COUNTS["candidate_skills"] == 25
    assert len(parsed.role_skills) == EXPECTED_COUNTS["role_skills"] == 30
    assert len(parsed.candidate_projects) == EXPECTED_COUNTS["candidate_projects"] == 6
    assert len(parsed.project_skills) == EXPECTED_COUNTS["project_skills"] == 24
    assert len(parsed.candidate_languages) == EXPECTED_COUNTS["candidate_languages"] == 2
    assert len(parsed.candidate_locations) == EXPECTED_COUNTS["candidate_locations"] == 1
    assert (
        len(parsed.candidate_certifications)
        == EXPECTED_COUNTS["candidate_certifications"]
        == 4
    )

    # 4. Link-table set equality
    parsed_role_skills = {(r.role_ref, r.skill_ref) for r in parsed.role_skills}
    assert parsed_role_skills == EXPECTED_ROLE_SKILLS

    parsed_project_skills = {(p.project_ref, p.skill_ref) for p in parsed.project_skills}
    assert parsed_project_skills == EXPECTED_PROJECT_SKILLS

    parsed_role_orgs = {
        (r.role_ref, r.organization_ref) for r in parsed.role_organizations
    }
    assert parsed_role_orgs == EXPECTED_ROLE_ORGS

    # 5. No validation retries (provider returned valid output first try)
    assert result.validation_retries == 0
    assert provider.feedback[0] == ()

    # 6. Canonical vocab coverage — all 10 controlled vocab items present
    canonical_names = {s.name for s in parsed.skills}
    assert set(CONTROLLED_VOCAB).issubset(canonical_names), f"Missing controlled vocab: {set(CONTROLLED_VOCAB) - canonical_names}"
    # Every skill must have a canonical name (not necessarily from controlled vocab)
    assert all(s.name for s in parsed.skills)

    # 7. Evidence is retained on every candidate skill.
    assert all(link.evidence=="stated" for link in parsed.candidate_skills)

    # 8. No dangling references (validated by schema already, sanity-check subset)
    role_ids = {r.local_id for r in parsed.roles}
    skill_ids = {s.local_id for s in parsed.skills}
    org_ids = {o.local_id for o in parsed.organizations}
    proj_ids = {p.local_id for p in parsed.projects}
    for cr in parsed.candidate_roles:
        assert cr.role_ref in role_ids
    for rs in parsed.role_skills:
        assert rs.role_ref in role_ids
        assert rs.skill_ref in skill_ids
    for ro in parsed.role_organizations:
        assert ro.role_ref in role_ids
        assert ro.organization_ref in org_ids
    for ps in parsed.project_skills:
        assert ps.project_ref in proj_ids
        assert ps.skill_ref in skill_ids


@pytest.mark.asyncio
async def test_parsing_completeness_from_llm_profile(parsing_service, kitchen_sink_fixture):
    """Validate the expected fixture payload itself is a valid CVExtraction (catches generator bugs)."""
    settings = LLMSettings()
    payload = kitchen_sink_fixture["expected_profile"]
    # Should not raise
    llm_profile = CVExtraction.model_validate(payload)
    assert llm_profile.schema_version == settings.schema_version
    # Re-validate via to_parsed_profile path used by the service
    parsed = to_parsed_profile(
        llm_profile,
        candidate_id=uuid4(),
        telegram_id=999000001,
        document_id=uuid4(),
    )
    assert len(parsed.roles) == 5
    assert len(parsed.skills) == 25
    assert len(parsed.projects) == 6


def test_extracted_text_contains_all_entities(kitchen_sink_fixture):
    """The PDF text extraction should surface all entities (else LLM can't parse them)."""
    trusted_text = _extract_text(kitchen_sink_fixture["pdf_path"])
    # Normalize whitespace to handle line-wrapped text like "System\nDesign"
    normalized_text = " ".join(trusted_text.split())
    required_markers = [
        "ALEXANDER KITCHEN SINK",
        "Principal Engineer",
        "TechCorp Global",
        "GraphML Platform",
        "Python",
        "PostgreSQL",
        "AWS",
        "Kubernetes",
        "Machine Learning",
        "System Design",
        "Leadership",
        "Agile",
        "San Francisco",
        "AWS Solutions Architect",
        "TensorFlow",
    ]
    for marker in required_markers:
        assert marker in normalized_text, f"Extracted text missing: {marker}"
