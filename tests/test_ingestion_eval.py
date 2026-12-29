"""The evaluation must accept a right answer and name the exact fault in a wrong one."""

import json
from copy import deepcopy

import pytest

from job_matching.core.config import LLMSettings
from job_matching.services.cv_validation import CVValidator
from job_matching.services.parsing import LLMResult
from scripts.ingestion_eval import __main__ as cli
from scripts.ingestion_eval.resumes import PAIRS, RESUMES
from scripts.ingestion_eval.score import _in_text, expected_skills, ideal, score_parse

CVS = {resume.id: resume for resume in RESUMES}


def failures(resume_id, change=lambda payload: None):
    resume = CVS[resume_id]
    payload = deepcopy(ideal(resume, cli.SCHEMA))
    change(payload)
    checks = score_parse(resume, CVValidator().validate(payload))
    return {check.field for check in checks if not check.ok}


def test_documents_reach_the_model_unchanged(tmp_path):
    texts = cli.trusted_texts(tmp_path)
    assert len(texts) == len(CVS) >= 20


@pytest.mark.parametrize("resume", RESUMES, ids=lambda resume: resume.id)
def test_labels_are_stated_in_the_cv_and_a_perfect_answer_passes(resume):
    def stated(label):
        return any(_in_text(name, resume.text) for name in label.split("|"))

    labels = [
        *expected_skills(resume),
        *resume.not_skills,
        *(job.organization for job in resume.jobs if job.organization),
        *(name for name, _ in resume.languages),
        *(name for name, _ in resume.certifications),
        *(issuer for _, issuer in resume.certifications if issuer),
    ]
    assert [label for label in labels if not stated(label)] == []
    assert failures(resume.id) == set()


def test_pairs_name_known_cvs():
    assert {end[0] for pair in PAIRS for end in (pair.left, pair.right)} <= set(CVS)


def _fold(payload):
    projects = payload["roles"][0]["projects"]
    projects[0]["description"] = "Pipelines, dashboards and an admin portal."
    del projects[1:]


@pytest.mark.parametrize(
    ("resume_id", "change", "field"),
    [
        ("01-baseline", lambda p: p["skills"].pop(), "skill.found"),
        (
            "01-baseline",
            lambda p: p["skills"].append({"name": "Haskell"}),
            "skill.stated_but_not_in_text",
        ),
        (
            "01-baseline",
            lambda p: p["skills"][0].update(evidence="inferred"),
            "skill.evidence",
        ),
        (
            "02-same-person-newer-cv",
            lambda p: p["roles"][0].update(title="Senior Backend Developer"),
            "role.title_without_level",
        ),
        ("03-promotion", lambda p: p["roles"][0]["periods"].pop(), "period.from"),
        (
            "03-promotion",
            lambda p: p["roles"][0]["periods"][0].update(seniority="senior"),
            "period.seniority",
        ),
        (
            "04-self-employed",
            lambda p: p["roles"][0].update(organization={"name": "Lagos Shops"}),
            "role.organization",
        ),
        (
            "05-marketplace-and-named-client",
            lambda p: p["roles"][0]["periods"][0].update(engagement_type="contract"),
            "period.engagement",
        ),
        ("06-several-works-in-one-bullet", _fold, "project.found"),
        (
            "07-one-work-over-several-bullets",
            lambda p: p["roles"][0]["projects"].append({"name": "Store data locally"}),
            "project.extra",
        ),
        (
            "08-remote-is-not-a-place",
            lambda p: p.update(location={"city": "Toronto", "country": "Canada"}),
            "location",
        ),
        (
            "09-city-without-country",
            lambda p: p["location"].update(country="Kenya"),
            "location.country",
        ),
        (
            "11-mixed-date-formats",
            lambda p: p["roles"][1]["periods"][0].update(to="2021-08-01"),
            "period.to",
        ),
        ("13-overlapping-jobs", lambda p: p["roles"].pop(), "role.found"),
        ("15-confusable-skills", lambda p: p["skills"].pop(0), "skill.found"),
        (
            "16-skills-the-person-lacks",
            lambda p: p["skills"].append({"name": "Rust"}),
            "skill.absent",
        ),
        (
            "17-certifications",
            lambda p: p["certifications"].append({"name": "CISSP"}),
            "certification.extra",
        ),
        (
            "17-certifications",
            lambda p: p["certifications"][4].update(issuer="Docker"),
            "certification.issuer",
        ),
        (
            "18-languages",
            lambda p: p["languages"].append({"name": "Python"}),
            "language.extra",
        ),
        (
            "18-languages",
            lambda p: p["languages"][4].update(proficiency="native"),
            "language.proficiency",
        ),
        (
            "20-headline-without-jobs",
            lambda p: p["roles"].append(
                {"title": "ML Engineer", "organization": {"name": "Birds"}}
            ),
            "role.extra",
        ),
        (
            "22-clients-products-and-figures",
            lambda p: p["roles"][0]["projects"][1].update(
                name="Build PillTrack inventory"
            ),
            "project.reusable_wording",
        ),
        (
            "26-long-career",
            lambda p: p["roles"][0]["projects"][0].update(skills=[]),
            "project.skill",
        ),
    ],
)
def test_each_fault_is_reported_under_its_own_field(resume_id, change, field):
    assert field in failures(resume_id, change)


async def test_a_run_is_recorded_with_its_versions_and_scored_again(
    tmp_path, monkeypatch, capsys
):
    class PerfectModel:
        def __init__(self, settings):
            pass

        async def parse(self, trusted_text, schema, validation_categories):
            resume = next(r for r in RESUMES if trusted_text.startswith(r.name.upper()))
            return LLMResult(ideal(resume, cli.SCHEMA), "synthetic", 10, 5)

    monkeypatch.setattr(cli, "HTTPStructuredResumeLLM", PerfectModel)
    output = tmp_path / "run.jsonl"
    await cli.run(output, 2, 4, ["01-baseline", "25-sparse"])
    header, *rows = map(json.loads, output.read_text().splitlines())
    assert header["run"]["prompt_version"] == LLMSettings().prompt_version
    assert {(r["cv"], r["trial"], r["error"]) for r in rows} == {
        (cv, trial, None) for cv in ("01-baseline", "25-sparse") for trial in (0, 1)
    }
    assert await cli.score(output)
    assert "=== Trial 1 ===" in capsys.readouterr().out
    with pytest.raises(FileExistsError):
        await cli.run(output, 1, 1, ["25-sparse"])
