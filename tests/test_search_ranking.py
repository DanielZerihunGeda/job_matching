import pytest

from job_matching.core.config import SearchSettings
from job_matching.schemas.matching import CandidateMatchRequest
from job_matching.services.agent_search.criteria import (
    ProposedCriterion,
    accept_criteria,
)
from job_matching.services.agent_search.ranking import check_rows, rank


def criteria(**options):
    text = "Python Java payments Addis 4 years"
    return accept_criteria(
        text,
        [
            ProposedCriterion(kind=kind, observed=word, **opts)
            for word, (kind, opts) in options.items()
        ],
        SearchSettings(),
    )[0]


def row(name, *scores):
    return {
        "candidateId": name,
        "evidence": [
            {"criterionId": f"c{i}", "score": s, "matched": "name" if s else None}
            for i, s in enumerate(scores, 1)
        ],
    }


def test_all_criteria_contribute_and_unmet_mandatory_criteria_are_reported():
    items = criteria(Python=("skill", {}), Java=("skill", {}), payments=("work", {}))
    rows = check_rows([row("a", 1, 0.4, 0.694)], items)
    result = rank(
        rows, items, CandidateMatchRequest(job_description="Python Java payments")
    )
    assert result.matches[0].final_score == pytest.approx(1 / 3, abs=1e-6)
    assert [c.id for c in result.unmet] == ["c2", "c3"]
    assert result.matches[0].semantic_signals[0].evidence_present


@pytest.mark.parametrize(
    "strength,expected", [("mandatory", ["z"]), ("preferred", ["z", "a", "b"])]
)
def test_location_gate_years_partial_credit_and_stable_order(strength, expected):
    items = criteria(
        Addis=("city", {"strength": strength}),
        **{"4 years": ("experience_years", {"minimumYears": 4})},
    )
    rows = check_rows(
        [row("b", 0, 0.5), row("a", 0, 0.5), row("z", 1.00000001, 0.5)], items
    )
    result = rank(rows, items, CandidateMatchRequest(job_description="Addis 4 years"))
    assert [match.candidate_id for match in result.matches] == expected
    assert result.matches[0].final_score == 0.75


@pytest.mark.parametrize(
    "rows",
    [
        [row("a")],
        [row("a", 1, 1)],
        [row("a", 1), row("a", 0)],
        [row("a", 1.2)],
        [row("a", None)],
        [row("a", True)],
    ],
)
def test_invalid_evidence_is_rejected(rows):
    with pytest.raises(ValueError):
        check_rows(rows, criteria(Python=("skill", {})))


def test_null_evidence_never_satisfies_mandatory_location():
    items = criteria(Addis=("city", {}))
    record = row("one", 1)
    record["evidence"][0]["matched"] = None
    result = rank(
        check_rows([record], items),
        items,
        CandidateMatchRequest(job_description="Addis"),
    )
    assert result.matches == [] and result.unmet == items
