"""The eval must accept a right answer, name the fault in a wrong one, and gate on it."""

import csv
import json

import pytest

from job_matching.domain import ErrorCode, IngestionError
from job_matching.services.parsing import LLMResult
from scripts.parser_eval import __main__ as cli
from scripts.parser_eval.score import expected_skills, in_text

# Cases the current model fails live apart, so a paid run skips them. Their labels still count.
CASES = cli.load_cases() | cli.load_cases(cli.CASES / "failed_cases")
# normalize_text reads C, C++ and C# as one word, so one skill replaces the others.
BROKEN_BY_OUR_CODE = {"22-look-alike-skills"}


def failed(name, change=lambda payload: None):
    payload = cli.perfect_answer(CASES[name].expected)
    change(payload)
    checks = cli.score_answer(CASES[name], {"error": None, "payload": payload})
    return {check.field for check in checks if not check.passed}


@pytest.mark.parametrize("name", CASES)
def test_a_perfect_answer_passes(name):
    assert bool(failed(name)) == (name in BROKEN_BY_OUR_CODE)


@pytest.mark.parametrize("name", CASES)
def test_expected_names_appear_in_the_cv(name):
    case = CASES[name]
    if case.expected["outcome"] == "rejected":
        return
    want = case.expected
    labels = [
        *expected_skills(want),
        *want["not_skills"],
        *(r["organization"] for r in want["roles"] if r["organization"]),
        *(x["name"] for x in want["languages"]),
        *(c["name"] for c in want["certifications"]),
    ]
    missing = [x for x in labels if not any(in_text(n, case.text) for n in x.split("|"))]
    assert missing == []
    # An implied skill that the CV names would really be a stated one.
    assert not any(in_text(n, case.text) for x in want["inferred_skills"] for n in x.split("|"))


def role(payload, **changes):
    payload["roles"][0].update(changes)


def period(payload, **changes):
    payload["roles"][0]["periods"][0].update(changes)


def fold_projects(payload):
    projects = payload["roles"][0]["projects"]
    projects[0]["description"] = "Pipelines, dashboards and an admin portal."
    del projects[1:]


@pytest.mark.parametrize(
    ("name", "change", "field"),
    [
        ("01-complete", lambda p: p["candidate"].update(phone="123"), "candidate.phone"),
        ("01-complete", lambda p: p["skills"].pop(), "skill.found"),
        ("01-complete", lambda p: p["skills"][0].update(evidence="inferred"), "skill.evidence"),
        ("01-complete", lambda p: p["skills"].append({"name": "Haskell"}), "skill.stated_are_in_the_cv"),
        ("01-complete", lambda p: p["roles"][0]["projects"][0].update(skills=[]), "project.skill"),
        ("04-sparse", lambda p: p["roles"].append({"title": "Clerk", "organization": {"name": "X"}}), "role.nothing_extra"),
        ("05-promotion", lambda p: p["roles"][0]["periods"].pop(), "period.found"),
        ("05-promotion", lambda p: period(p, seniority="senior"), "period.seniority"),
        ("07-overlapping-jobs", lambda p: p["roles"].pop(), "role.found"),
        ("08-self-employed", lambda p: role(p, organization={"name": "Lagos Shops"}), "role.organization"),
        ("09-freelance-platform", lambda p: period(p, engagement_type="contract"), "period.engagement_type"),
        # The level must be in its own field. A level left in the title does not count.
        ("10-internship", lambda p: (role(p, title="Data Analyst Intern"), period(p, seniority=None)), "period.seniority"),
        ("12-abbreviated-level", lambda p: role(p, title="Sr. Security Engineer"), "role.title_has_no_level"),
        ("14-head-of", lambda p: period(p, seniority="lead"), "period.seniority"),
        ("18-mixed-date-formats", lambda p: p["roles"][2]["periods"][0].update(to="2020-02-01"), "period.to"),
        ("19-missing-dates", lambda p: role(p, periods=[]), "period.found"),
        ("20-end-before-start", lambda p: role(p, periods=[{"from": "2020-03-01", "to": "2022-09-01"}]), "period.nothing_extra"),
        ("21-skill-short-names", lambda p: p["skills"].append({"name": "JS"}), "skill.listed_once"),
        ("23-skills-the-person-lacks", lambda p: p["skills"].append({"name": "Rust"}), "skill.not_claimed"),
        ("24-implied-skills", lambda p: p["skills"][-1].update(evidence="stated"), "skill.evidence"),
        ("25-several-works-in-one-bullet", fold_projects, "project.found"),
        ("25-several-works-in-one-bullet", lambda p: p["roles"][0]["projects"][2].update(name="Build the SkyLedger portal"), "project.no_client_or_product_names"),
        ("26-one-work-over-several-bullets", lambda p: p["roles"][0]["projects"].append({"name": "Store data"}), "project.nothing_extra"),
        ("28-city-without-country", lambda p: p["location"].update(country="Kenya"), "location.country"),
        ("29-remote-is-not-a-place", lambda p: p.update(location={"city": "Toronto", "country": "Canada"}), "location.found"),
        ("30-language-levels", lambda p: p["languages"].append({"name": "Python"}), "language.nothing_extra"),
        ("30-language-levels", lambda p: p["languages"][4].update(proficiency="native"), "language.proficiency"),
        ("31-certificates", lambda p: p["certifications"].append({"name": "CISSP"}), "certification.nothing_extra"),
        ("31-certificates", lambda p: p["certifications"][2].update(issuer="Docker"), "certification.issuer"),
        ("37-not-a-cv", lambda p: p["candidate"].update(full_name="Saffron Cloudworks"), "outcome"),
    ],
)
def test_each_fault_is_reported_under_its_own_field(name, change, field):
    assert field in failed(name, change)


CHOSEN = {n: CASES[n] for n in ("01-complete", "04-sparse", "38-no-name")}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A fake model that is perfect except where a test says otherwise."""
    faults = {}

    class Model:
        def __init__(self, settings):
            pass

        async def parse(self, trusted_text, schema, validation_categories):
            case = next(c for c in CASES.values() if c.text == trusted_text)
            if isinstance(fault := faults.get(case.id), Exception):
                raise fault
            payload = cli.perfect_answer(case.expected)
            if fault:
                fault(payload)
            return LLMResult(payload, "fake", 10, 5)

    monkeypatch.setattr(cli, "HTTPStructuredResumeLLM", Model)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "BASELINE", tmp_path / "baseline.json")
    monkeypatch.setattr(cli, "load_cases", lambda: dict(CHOSEN))
    return faults


def lose_name(payload):
    payload["candidate"]["full_name"] = "Someone Else"


async def test_a_run_saves_verifiable_results_and_can_be_scored_again(workspace):
    folder, run = await cli.run_cases(dict(CHOSEN), 2, 4)
    assert {p.name for p in folder.iterdir()} == {"answers.jsonl", "checks.jsonl", "summary.csv", "run.json"}
    assert json.loads((folder / "run.json").read_text()) == run
    assert run["answers"] == 6 and run["no_answer"] == 0
    checks = [json.loads(x) for x in (folder / "checks.jsonl").read_text().splitlines()]
    assert {"case", "trial", "field", "item", "expected", "actual", "passed"} == set(checks[0])
    assert all(c["passed"] for c in checks)
    with (folder / "summary.csv").open() as file:
        rows = {(r["kind"], r["name"]): r for r in csv.DictReader(file)}
    assert rows["case", "01-complete"]["pass_rate"] == "1.000"  # noqa: S105
    assert rows["field", "candidate.name"]["total"] == "4"

    again, _ = cli.rescore(folder)
    assert again != folder
    assert (again / "checks.jsonl").read_text() == (folder / "checks.jsonl").read_text()


async def test_the_gate_blocks_only_cases_that_got_worse(workspace, capsys):
    workspace["04-sparse"] = lose_name
    folder, run = await cli.run_cases(dict(CHOSEN), 1, 4)
    assert cli.report(folder, run) == 2, "nothing to compare with yet"
    cli.approve(folder)

    folder, run = await cli.run_cases(dict(CHOSEN), 1, 4)
    assert cli.report(folder, run) == 0
    assert run["gate"]["known_failures"] == ["04-sparse"]

    workspace["01-complete"] = lose_name
    folder, run = await cli.run_cases(dict(CHOSEN), 1, 4)
    assert cli.report(folder, run) == 1
    assert run["gate"]["regressions"] == ["01-complete"]
    assert "Gate: regressed" in capsys.readouterr().out


async def test_missing_answers_and_partial_runs_give_no_verdict(workspace):
    folder, _ = await cli.run_cases(dict(CHOSEN), 1, 4)
    cli.approve(folder)
    folder, run = await cli.run_cases({"04-sparse": CHOSEN["04-sparse"]}, 1, 4)
    assert cli.report(folder, run) == 2
    with pytest.raises(SystemExit):
        cli.approve(folder)

    workspace["01-complete"] = IngestionError(ErrorCode.LLM_TIMEOUT, True, "slow")
    folder, run = await cli.run_cases(dict(CHOSEN), 1, 4)
    assert run["no_answer"] == 1
    assert cli.report(folder, run) == 2


def test_the_review_page_shows_every_case(tmp_path):
    cli.write_review(tmp_path / "review.html", CASES)
    page = (tmp_path / "review.html").read_text()
    assert all(name in page for name in CASES)
