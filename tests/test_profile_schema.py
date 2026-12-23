"""Complete profile contract behavior tests."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from job_matching.schemas import ParsedProfile, ProfileFacts
from job_matching.schemas.extraction import CVExtraction, to_parsed_profile


def minimal_payload() -> dict:
    return {
        "schema_version": "candidate-profile-v2",
        "candidate": {"full_name": "Synthetic Person"},
        "roles": [{"local_id": "role-1", "title": "Engineer"}],
        "organizations": [{"local_id": "org-1", "name": "Example Org"}],
        "projects": [{"local_id": "project-1", "name": "Example Project"}],
        "skills": [{"local_id": "skill-1", "name": "Python"}],
        "languages": [{"local_id": "language-1", "name": "English", "iso_code": "en"}],
        "locations": [
            {"local_id": "location-1", "city": "Test City", "country": "Ethiopia"}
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
    payload = ProfileFacts.model_validate(minimal_payload())
    candidate_id, document_id = uuid4(), uuid4()
    first = ParsedProfile.from_facts(
        payload, candidate_id=candidate_id, telegram_id=123, document_id=document_id
    )
    second = ParsedProfile.from_facts(
        payload, candidate_id=candidate_id, telegram_id=123, document_id=document_id
    )
    assert first.candidate.telegram_id == 123
    assert first.roles[0].role_id == second.roles[0].role_id
    assert first.projects[0].project_id == second.projects[0].project_id


def test_llm_cannot_supply_candidate_identity() -> None:
    payload = nested_cv()
    payload["candidate"]["telegram_id"] = 999
    with pytest.raises(ValidationError):
        CVExtraction.model_validate(payload)


def test_llm_cannot_supply_role_or_project_embeddings() -> None:
    payload = nested_cv()
    payload["roles"][0].update(embedding=[0.1, 0.2], embedding_model="untrusted-model")
    payload["projects"][0].update(
        embedding=[0.1, 0.2], embedding_model="untrusted-model"
    )

    with pytest.raises(ValidationError):
        CVExtraction.model_validate(payload)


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
        ProfileFacts.model_validate(payload)


def test_periods_are_unique_by_role_and_start_and_validate_project_links():
    data = minimal_payload()
    data["role_projects"] = [{"role_ref": "role-1", "project_ref": "project-1"}]
    data["candidate_roles"] = [
        {"role_ref": "role-1", "from_date": "2020-01-01", "seniority": "II"},
        {"role_ref": "role-1", "from_date": "2023-01-01", "engagement_type": "FT"},
    ]
    profile = ProfileFacts.model_validate(data)
    assert profile.candidate_roles[0].seniority == "mid"
    assert profile.candidate_roles[1].engagement_type == "full-time"
    data["candidate_roles"].append(data["candidate_roles"][1])
    with pytest.raises(ValidationError, match="duplicate"):
        ProfileFacts.model_validate(data)
    data["candidate_roles"].pop()
    for ref in ("role_ref", "project_ref"):
        with pytest.raises(ValidationError, match="dangling"):
            ProfileFacts.model_validate(
                {**data, "role_projects": [{**data["role_projects"][0], ref: "bad"}]}
            )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Sr", "senior"),
        ("Snr", "senior"),
        ("Jr", "junior"),
        ("Mid-level", "mid"),
        ("I", "junior"),
        ("III", "senior"),
        ("L5", None),
        ("Wizard", None),
    ],
)
def test_enum_warnings(raw, expected):
    from job_matching.schemas.profile import CandidateRole

    warnings = []
    period = CandidateRole.model_validate(
        {"role_ref": "r", "seniority": raw}, context={"warnings": warnings}
    )
    assert period.seniority == expected
    assert len(warnings) == int(expected is None)


def nested_cv():
    return {
        "schema_version": "candidate-profile-v2",
        "candidate": {"full_name": "Synthetic Person"},
        "roles": [
            {
                "title": "Developer",
                "skills": [{"name": "Python", "evidence": "inferred"}],
                "periods": [{"from": "2022-01-01"}],
            }
        ],
        "projects": [{"name": "Search"}],
        "skills": [{"name": "python", "evidence": "stated"}],
    }


def test_nested_cv_builds_all_links_and_merges_skill_evidence():
    cv = nested_cv()
    cv["roles"].append(
        {
            "title": "QA",
            "organization": {"name": "Ease"},
            "skills": [{"name": "Python"}],
            "projects": [{"name": "Bot", "skills": [{"name": "Python"}]}],
        }
    )
    profile = to_parsed_profile(
        CVExtraction.model_validate(cv),
        candidate_id=uuid4(),
        telegram_id=12,
        document_id=uuid4(),
    )
    assert len(profile.skills) == len(profile.candidate_skills) == 1
    assert profile.candidate_skills[0].evidence == "stated"
    assert len(profile.role_skills) == 2
    assert (
        len(profile.role_organizations)
        == len(profile.role_projects)
        == len(profile.project_skills)
        == 1
    )
    assert profile.role_projects[0].role_ref == profile.roles[1].local_id
    # The Candidate links to every project, including work done in a job.
    assert [link.project_ref for link in profile.candidate_projects] == [
        project.local_id for project in profile.projects
    ]


def test_role_has_no_description_to_absorb_project_text():
    cv = nested_cv()
    cv["roles"][0]["description"] = "Built a search service"
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        CVExtraction.model_validate(cv)


def test_graph_contract_rejects_v1_even_with_no_entities():
    with pytest.raises(ValidationError, match="schema_version"):
        ProfileFacts.model_validate(
            {
                "schema_version": "candidate-profile-v1",
                "candidate": {"full_name": "Example"},
            }
        )


@pytest.mark.parametrize("section", [True, False])
def test_projects_listed_as_jobs_are_not_roles_and_are_not_lost(section):
    from job_matching.services.cv_validation import CVValidator

    cv = nested_cv()
    if not section:
        cv["projects"] = []
    cv["roles"].append({"title": "Search tool", "projects": [{"name": "Build search"}]})
    extraction = CVValidator().validate(cv)
    assert [role.title for role in extraction.roles] == ["Developer"]
    assert [project.name for project in extraction.projects] == [
        "Search" if section else "Build search"
    ]


def test_independent_is_not_an_employer():
    from job_matching.services.cv_validation import CVValidator

    cv = nested_cv()
    cv["roles"][0]["organization"] = {"name": "Independent"}
    (role,) = CVValidator().validate(cv).roles
    assert role.organization is None and role.periods


def test_role_without_employer_or_dates_is_dropped():
    from job_matching.services.cv_validation import CVValidator

    cv = nested_cv()
    cv["roles"].append({"title": "Data Researcher"})
    validator = CVValidator()
    extraction = validator.validate(cv)
    assert [role.title for role in extraction.roles] == ["Developer"]
    assert validator.warnings == ["roles[1]: expected an employer or dates"]
