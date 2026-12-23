import pytest

from job_matching.core.config import SearchSettings
from job_matching.services.agent_search.criteria import (
    ProposedCriterion,
    accept_criteria,
)


@pytest.mark.parametrize(
    "text,quote",
    [
        ("find", "Python"),
        ("find", "find"),
        ("find me good candidates", "good candidates"),
        ("hello", "hello"),
        ("JavaScript", "Java"),
        ("C++", "C"),
        ("find me good candidates", "me"),
    ],
)
def test_only_quoted_requirements_are_accepted(text, quote):
    accepted, errors = accept_criteria(
        text,
        [ProposedCriterion(kind="skill", observed=quote, terms=["Python"])],
        SearchSettings(),
    )
    assert not accepted
    assert quote in errors[0] and "skill" in errors[0]


def test_accepts_punctuation_multiline_quotes_and_number_words():
    proposals = [
        ProposedCriterion(kind="skill", observed=name)
        for name in ["C++", "C#", ".NET", "C#", "Spring Boot"]
    ] + [
        ProposedCriterion(kind="experience_years", observed=quote, minimum_years=value)
        for quote, value in [
            ("3+ years", 5),
            ("five years", 5),
            ("3+ years", 3),
            ("13 years", 3),
            ("twenty-five years", 5),
        ]
    ]
    accepted, errors = accept_criteria(
        "C++ C# .NET Spring\n BOOT 3+ years five years 13 years twenty-five years",
        proposals,
        SearchSettings(name_threshold=0.9),
    )
    assert len(errors) == 3
    assert [c.terms for c in accepted[:4]] == [
        ["c++"],
        ["c#"],
        [".net"],
        ["spring boot"],
    ]
    assert accepted[0].threshold == 0.9
    assert [c.id for c in accepted] == ["c1", "c2", "c3", "c4", "c5", "c6"]


@pytest.mark.parametrize("name", ["ASP.NET", "VB.NET", "Socket.IO", "ASP.NET Core"])
def test_skill_names_with_dots_are_not_contact_details(name):
    accepted, errors = accept_criteria(
        name, [ProposedCriterion(kind="skill", observed=name)], SearchSettings()
    )
    assert not errors and accepted[0].observed == name


def test_project_counts_are_not_years_of_experience():
    quotes = [
        "2+ substantial AI/ML projects",
        "at least five years",
        "3+ yrs",
        "5 años de experiencia",
    ]
    accepted, errors = accept_criteria(
        ", ".join(quotes),
        [
            ProposedCriterion(
                kind="experience_years", observed=quote, minimum_years=years
            )
            for quote, years in zip(quotes, [2, 5, 3, 5], strict=True)
        ],
        SearchSettings(),
    )
    assert [c.minimum_years for c in accepted] == [5, 3, 5]
    assert len(errors) == 1 and "work" in errors[0]
