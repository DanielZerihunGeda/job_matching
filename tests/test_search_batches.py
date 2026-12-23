from job_matching.core.config import Settings
from job_matching.services.agent_search.batches import batches
from job_matching.services.agent_search.criteria import (
    ProposedCriterion,
    accept_criteria,
)


def test_group_by_first_seen_kind_with_request_wide_ids_and_bound_values():
    settings = Settings()
    skills = [f"skill{i}" for i in range(40)]
    proposed = [
        ProposedCriterion(kind="skill", observed=skills[0]),
        ProposedCriterion(kind="work", observed="build dashboards"),
        ProposedCriterion(kind="experience_years", observed="5 years", minimum_years=5),
        *(ProposedCriterion(kind="skill", observed=s) for s in skills[1:]),
    ]
    criteria, errors = accept_criteria(
        " ".join(c.observed for c in proposed), proposed, settings.search
    )
    assert not errors
    vector = [0.5] * settings.embedding.dimensions
    names, work, years = batches(criteria, [vector], settings)
    assert [b.kind for b in (names, work, years)] == [
        "skill",
        "work",
        "experience_years",
    ]
    assert len(names.criteria) == 40
    assert names.params["criteria"][-1] == {"id": "c42", "terms": ["skill39"]}
    assert work.params == {
        "criteria": [{"id": "c2", "vector": vector}],
        "candidateIds": None,
        "embeddingModel": settings.embedding.model,
        "wordScore": settings.search.word_match_score,
    }
    assert years.params["criteria"] == [{"id": "c3", "years": 5}]
    assert not batches([], [], settings)


def test_nineteen_requirements_across_ten_kinds_keep_their_original_ids():
    settings = Settings()
    proposed = [
        ProposedCriterion(kind="skill", observed=skill)
        for skill in (
            "Java",
            "Python",
            "SQL",
            "Go",
            "React",
            "C++",
            "Git",
            "Docker",
            "Linux",
            "Kotlin",
        )
    ] + [
        ProposedCriterion(kind="work", observed="build classifiers"),
        ProposedCriterion(kind="experience_years", observed="3 years", minimum_years=3),
        ProposedCriterion(kind="language", observed="English"),
        ProposedCriterion(kind="industry", observed="Finance"),
        ProposedCriterion(kind="role_title", observed="Developer"),
        ProposedCriterion(kind="employment_type", observed="contract"),
        ProposedCriterion(kind="city", observed="Addis"),
        ProposedCriterion(kind="country", observed="Ethiopia"),
        ProposedCriterion(kind="certification", observed="Certificate"),
    ]
    criteria, errors = accept_criteria(
        " ".join(c.observed for c in proposed), proposed, settings.search
    )
    assert not errors
    groups = batches(criteria, [[0.25] * settings.embedding.dimensions], settings)
    assert len(groups) == 10
    assert [c.id for group in groups for c in group.criteria] == [
        f"c{i}" for i in range(1, 20)
    ]
