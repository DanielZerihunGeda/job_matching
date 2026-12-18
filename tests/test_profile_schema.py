"""Complete profile contract behavior tests."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from job_matching.schemas import LLMProfile, ParsedProfile


def minimal_payload() -> dict:
    return {
        "schema_version": "candidate-profile-v1",
        "candidate": {"full_name": "Synthetic Person"},
        "roles": [{"local_id": "role-1", "title": "Engineer"}],
        "organizations": [{"local_id": "org-1", "name": "Example Org"}],
        "projects": [{"local_id": "project-1", "name": "Example Project"}],
        "skills": [{"local_id": "skill-1", "name": "Python"}],
        "languages": [{"local_id": "language-1", "name": "English", "iso_code": "en"}],
        "locations": [
            {"local_id": "location-1", "city": "Test City", "country_code": "ET"}
        ],
        "certifications": [
            {"local_id": "cert-1", "name": "Example", "issuer": "Issuer"}
        ],
        "candidate_roles": [{"role_ref": "role-1", "is_current": True}],
        "role_organizations": [{"role_ref": "role-1", "organization_ref": "org-1"}],
        "candidate_skills": [{"skill_ref": "skill-1", "proficiency": "advanced"}],
        "role_skills": [
            {"role_ref": "role-1", "skill_ref": "skill-1", "is_primary": False}
        ],
        "candidate_projects": [{"project_ref": "project-1"}],
        "project_skills": [
            {"project_ref": "project-1", "skill_ref": "skill-1", "is_primary": True}
        ],
        "candidate_languages": [
            {"language_ref": "language-1", "proficiency": "fluent", "is_native": False}
        ],
        "candidate_locations": [{"location_ref": "location-1"}],
        "candidate_certifications": [
            {"certification_ref": "cert-1", "credential_id": "synthetic-credential"}
        ],
    }


def test_trusted_identity_is_injected_and_role_project_ids_are_deterministic() -> None:
    payload = LLMProfile.model_validate(minimal_payload())
    candidate_id, document_id = uuid4(), uuid4()
    first = ParsedProfile.from_llm(
        payload, candidate_id=candidate_id, telegram_id=123, document_id=document_id
    )
    second = ParsedProfile.from_llm(
        payload, candidate_id=candidate_id, telegram_id=123, document_id=document_id
    )
    assert first.candidate.telegram_id == 123
    assert first.roles[0].role_id == second.roles[0].role_id
    assert first.projects[0].project_id == second.projects[0].project_id


def test_llm_cannot_supply_candidate_identity() -> None:
    payload = minimal_payload()
    payload["candidate"]["telegram_id"] = 999
    with pytest.raises(ValidationError):
        LLMProfile.model_validate(payload)


def test_llm_cannot_supply_role_or_project_embeddings() -> None:
    payload = minimal_payload()
    payload["roles"][0].update(
        embedding=[0.1, 0.2], embedding_model="untrusted-model"
    )
    payload["projects"][0].update(
        embedding=[0.1, 0.2], embedding_model="untrusted-model"
    )

    with pytest.raises(ValidationError):
        LLMProfile.model_validate(payload)


@pytest.mark.parametrize(
    "mutation", ["dangling", "duplicate", "bad_date", "bad_embedding", "bad_iso"]
)
def test_invalid_graph_payloads_never_reach_projection(mutation: str) -> None:
    payload = minimal_payload()
    if mutation == "dangling":
        payload["candidate_skills"][0]["skill_ref"] = "missing"
    elif mutation == "duplicate":
        payload["skills"].append(dict(payload["skills"][0]))
    elif mutation == "bad_date":
        payload["projects"][0].update(start_date="2026-02-01", end_date="2025-01-01")
    elif mutation == "bad_embedding":
        payload["roles"][0]["embedding"] = [1.0]
    else:
        payload["languages"][0]["iso_code"] = "english"
    with pytest.raises(ValidationError):
        LLMProfile.model_validate(payload)
