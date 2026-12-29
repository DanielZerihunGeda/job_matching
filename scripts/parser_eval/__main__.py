"""Evaluate the CV parser on plain text, before anything reaches a database.

  check           score perfect answers. Free: tests the labels and our own code
  run             ask the configured LLM about every case, then score. PAID
  score RUN       score a saved run's answers again with today's code. Free
  approve RUN     make a run the baseline that later runs must not fall below
  review FILE     write every CV beside its expected answer as one HTML page

CV text -> LLM -> validation -> ParsedProfile -> compared with cases/*.expected.json.
Nothing here opens PostgreSQL or Neo4j, or matches entities between CVs.

Exit code: 0 the gate passed, 1 a case got worse, 2 no verdict.
Run from the repository root: uv run python -m scripts.parser_eval check
"""

import argparse
import asyncio
import csv
import hashlib
import html
import json
import subprocess
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from uuid import NAMESPACE_URL, uuid5

from job_matching.core.config import LLMSettings
from job_matching.domain import ErrorCode, IngestionError
from job_matching.schemas.extraction import to_parsed_profile
from job_matching.schemas.profile import ParsedProfile
from job_matching.services.cv_validation import CVValidator, envelope_errors
from job_matching.services.parsing import HTTPStructuredResumeLLM, ResumeParsingService

from .score import Check, first, score

HERE = Path(__file__).parent
CASES, RUNS, BASELINE = HERE / "cases", HERE / "runs", HERE / "baseline.json"
SCHEMA = "candidate-profile-v2"
VERDICTS = {"passed": 0, "regressed": 1}


@dataclass(frozen=True)
class Case:
    id: str
    text: str
    expected: dict
    sha: str


def load_cases(folder: Path = CASES) -> dict[str, Case]:
    cases = {}
    for path in sorted(folder.glob("*.txt")):
        text = path.read_text(encoding="utf-8")
        label = path.with_suffix(".expected.json").read_text(encoding="utf-8")
        sha = hashlib.sha256(f"{text}\0{label}".encode()).hexdigest()
        cases[path.stem] = Case(path.stem, text, json.loads(label), sha)
    return cases


def text_sha(case: Case) -> str:
    return hashlib.sha256(case.text.encode()).hexdigest()


def perfect_answer(expected: dict) -> dict:
    """What a model that makes no mistake would return."""

    def day(value: str | None, last: bool = False) -> str | None:
        if value and len(value) == 4:
            value += "-12" if last else "-01"
        return value and value + "-01"

    def works(items: list[dict]) -> list[dict]:
        return [
            {"name": w["name"], "skills": [{"name": first(s)} for s in w["skills"]]}
            for w in items
        ]

    if expected["outcome"] == "rejected":
        return {"schema_version": SCHEMA, "candidate": {"full_name": ""}}
    person, place = expected["candidate"], expected["location"]
    return {
        "schema_version": SCHEMA,
        "candidate": {
            "full_name": person["name"], "email": person["email"], "phone": person["phone"],
        },
        "location": place and {k: first(v) for k, v in place.items()},
        "roles": [
            {
                "title": first(role["title"]),
                "organization": role["organization"] and {"name": first(role["organization"])},
                "periods": [
                    {**p, "from": day(p["from"]), "to": day(p["to"], last=True)}
                    for p in role["periods"]
                ],
                "projects": works(role["projects"]),
            }
            for role in expected["roles"]
        ],
        "projects": works(expected["projects"]),
        "skills": [
            *({"name": first(s)} for s in expected["skills"]),
            *({"name": first(s), "evidence": "inferred"} for s in expected["inferred_skills"]),
        ],
        "languages": [{**x, "name": first(x["name"])} for x in expected["languages"]],
        "certifications": [{k: first(v) for k, v in c.items()} for c in expected["certifications"]],
    }


def ids(case_id: str) -> dict:
    owner = uuid5(NAMESPACE_URL, "parser-eval:" + case_id)
    return {"candidate_id": owner, "telegram_id": 1, "document_id": uuid5(owner, "cv")}


def to_profile(case_id: str, payload: dict | None) -> ParsedProfile | str:
    """The steps production takes after the model answers, or why they stopped."""
    if errors := envelope_errors(payload, SCHEMA):
        return "rejected: " + "; ".join(errors)
    try:
        return to_parsed_profile(CVValidator().validate(payload), **ids(case_id))
    except ValueError as error:
        return f"crashed: {error}"


def score_answer(case: Case, answer: dict) -> list[Check]:
    want = case.expected["outcome"]
    if answer["error"] not in (None, ErrorCode.LLM_INVALID_OUTPUT.value):
        got = "no answer: " + answer["error"]
        return [Check("outcome", "outcome", want, got, False)]
    profile = to_profile(case.id, answer["payload"])
    got = profile if isinstance(profile, str) else "profile"
    checks = [Check("outcome", "outcome", want, got, got.split(":")[0] == want)]
    if want == "profile" and isinstance(profile, ParsedProfile):
        checks += score(case.expected, case.text, profile)
    return checks


class Recorder:
    """Keep the raw answer. The service returns only the finished profile."""

    def __init__(self, provider) -> None:
        self.provider, self.payload, self.calls = provider, None, 0
        self.input_tokens = self.output_tokens = 0

    async def parse(self, trusted_text, schema, validation_categories):
        self.calls += 1
        result = await self.provider.parse(trusted_text, schema, validation_categories)
        self.payload = result.payload
        self.input_tokens += result.input_tokens or 0
        self.output_tokens += result.output_tokens or 0
        return result


async def ask(settings: LLMSettings, case: Case, trial: int) -> dict:
    recorder = Recorder(HTTPStructuredResumeLLM(settings))
    error, warnings, start = None, [], perf_counter()
    try:
        service = ResumeParsingService(settings, recorder)
        result = await service.parse(trusted_text=case.text, **ids(case.id))
        warnings = list(result.validation_warnings)
    except IngestionError as failure:
        error = failure.code.value
    except ValueError:
        # Our own code refused the answer. Scoring repeats it and says why.
        pass
    return {
        "case": case.id,
        "trial": trial,
        "text_sha": text_sha(case),
        "error": error,
        "warnings": warnings,
        "calls": recorder.calls,
        "seconds": round(perf_counter() - start, 3),
        "input_tokens": recorder.input_tokens,
        "output_tokens": recorder.output_tokens,
        "payload": recorder.payload,
    }


def judge(run: dict, results: dict[str, dict[int, list[Check]]], baseline: dict | None) -> dict:
    """A case passes only when every trial does. Known failures do not block."""
    passed = {
        name: all(c.passed for checks in trials.values() for c in checks)
        for name, trials in results.items()
    }
    before = baseline["cases"] if baseline else {}
    comparable = {n for n in passed if n in before and before[n]["sha"] == run["cases"][n]}
    verdict = {
        "passed": sorted(n for n in passed if passed[n]),
        "regressions": sorted(n for n in comparable if before[n]["passed"] and not passed[n]),
        "fixed": sorted(n for n in comparable if passed[n] and not before[n]["passed"]),
        "known_failures": sorted(n for n in comparable if not passed[n] and not before[n]["passed"]),
        "not_in_baseline": sorted(set(passed) - comparable),
    }
    if not baseline:
        reason = "no approved baseline yet"
    elif run["no_answer"]:
        reason = f"{run['no_answer']} answers never arrived"
    elif missing := sorted(set(before) - set(passed)):
        reason = f"cases in the baseline were not run: {', '.join(missing)}"
    elif run["trials"] < baseline["trials"]:
        reason = f"the baseline used {baseline['trials']} trials"
    else:
        return {"status": "regressed" if verdict["regressions"] else "passed", **verdict}
    return {"status": "no verdict", "reason": reason, **verdict}


def _git(*args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def save_run(answers: list[dict], cases: dict[str, Case], about: dict) -> tuple[Path, dict]:
    """Write one new folder. Nothing is ever overwritten."""
    results: dict[str, dict[int, list[Check]]] = defaultdict(dict)
    answers = sorted(answers, key=lambda a: (a["case"], a["trial"]))
    for answer in answers:
        checks = score_answer(cases[answer["case"]], answer)
        results[answer["case"]][answer["trial"]] = checks
    created = datetime.now(UTC)
    run = {
        **about,
        "scored_at": created.isoformat(timespec="seconds"),
        "scored_with_commit": _git("rev-parse", "HEAD"),
        "uncommitted_src_changes": bool(_git("status", "--porcelain", "--", "src")),
        "trials": min(len(trials) for trials in results.values()),
        "answers": len(answers),
        "no_answer": sum(
            a["error"] not in (None, ErrorCode.LLM_INVALID_OUTPUT.value) for a in answers
        ),
        "input_tokens": sum(a["input_tokens"] for a in answers),
        "output_tokens": sum(a["output_tokens"] for a in answers),
        "mean_seconds": round(sum(a["seconds"] for a in answers) / len(answers), 2),
        "cases": {name: cases[name].sha for name in results},
    }
    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else None
    run["gate"] = judge(run, results, baseline)

    folder = RUNS / created.strftime("%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True)
    _jsonl(folder / "answers.jsonl", answers)
    _jsonl(folder / "checks.jsonl", (
        {"case": name, "trial": trial, **asdict(check)}
        for name, trials in results.items()
        for trial, checks in trials.items()
        for check in checks
    ))
    _summary(folder / "summary.csv", results, run["gate"])
    (folder / "run.json").write_text(json.dumps(run, indent=2) + "\n")
    return folder, run


def _jsonl(path: Path, rows) -> None:
    lines = (json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    path.write_text("".join(lines), encoding="utf-8")


def _summary(path: Path, results: dict, gate: dict) -> None:
    fields: dict[str, list[bool]] = defaultdict(list)
    rows = []
    for name, trials in results.items():
        good = sum(all(c.passed for c in checks) for checks in trials.values())
        note = next((g for g in ("regressions", "fixed", "known_failures") if name in gate[g]), "")
        flaky = "unstable" if 0 < good < len(trials) else ""
        rows.append(("case", name, good, len(trials), " ".join(filter(None, (note, flaky)))))
        for checks in trials.values():
            for check in checks:
                fields[check.field].append(check.passed)
    with path.open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(("kind", "name", "passed", "total", "pass_rate", "note"))
        for kind, name, good, total, note in [
            *(("field", f, sum(p), len(p), "") for f, p in fields.items()), *rows
        ]:
            writer.writerow((kind, name, good, total, f"{good / total:.3f}", note))


def print_failures(checks: dict[str, list[Check]]) -> None:
    for name, found in checks.items():
        for text in dict.fromkeys(
            f"  {name}  {c.field}  {c.item}: expected {c.expected!r}, got {c.actual!r}"
            for c in found if not c.passed
        ):
            print(text)


def report(folder: Path, run: dict) -> int:
    rows = [json.loads(line) for line in (folder / "checks.jsonl").read_text().splitlines()]
    found = defaultdict(list)
    for row in rows:
        name = row.pop("case")
        row.pop("trial")
        found[name].append(Check(**row))
    gate = run["gate"]
    print("\nFailed checks")
    print_failures(found)
    print(f"\n{len(gate['passed'])}/{len(run['cases'])} cases passed every trial")
    for group in ("regressions", "fixed", "known_failures"):
        if gate[group]:
            print(f"{group}: {', '.join(gate[group])}")
    print(f"Gate: {gate['status']}" + (f" ({gate['reason']})" if "reason" in gate else ""))
    print(f"Saved in {folder}")
    return VERDICTS.get(gate["status"], 2)


async def run_cases(cases: dict[str, Case], trials: int, concurrency: int) -> tuple[Path, dict]:
    settings, limit = LLMSettings(), asyncio.Semaphore(concurrency)

    async def one(case: Case, trial: int) -> dict:
        async with limit:
            answer = await ask(settings, case, trial)
        print(case.id, trial, answer["error"] or "answered", answer["seconds"], flush=True)
        return answer

    answers = await asyncio.gather(*(one(c, t) for t in range(trials) for c in cases.values()))
    about = {
        "model": settings.model,
        "prompt_version": settings.prompt_version,
        "schema_version": settings.schema_version,
        "answered_with_commit": _git("rev-parse", "HEAD"),
    }
    return save_run(list(answers), cases, about)


def rescore(source: Path) -> tuple[Path, dict]:
    old = json.loads((source / "run.json").read_text())
    answers = [json.loads(x) for x in (source / "answers.jsonl").read_text().splitlines()]
    kept = ("model", "prompt_version", "schema_version", "answered_with_commit")
    cases = load_cases()
    if gone := {a["case"] for a in answers} - set(cases):
        raise SystemExit(f"These cases no longer exist: {', '.join(sorted(gone))}")
    # An answer to a different text says nothing about the text as it is now.
    changed = {a["case"] for a in answers if a["text_sha"] != text_sha(cases[a["case"]])}
    if changed:
        raise SystemExit(f"The CV text changed, so run these again: {', '.join(sorted(changed))}")
    return save_run(answers, cases, {k: old[k] for k in kept} | {"rescored_from": source.name})


def approve(source: Path) -> None:
    run = json.loads((source / "run.json").read_text())
    current = {name: case.sha for name, case in load_cases().items()}
    if run["no_answer"]:
        raise SystemExit("Some answers never arrived. Run again before approving.")
    if run["cases"] != current:
        raise SystemExit("The run does not cover today's cases. Run or score again first.")
    passed = set(run["gate"]["passed"])
    BASELINE.write_text(json.dumps({
        "run": source.name,
        "model": run["model"],
        "prompt_version": run["prompt_version"],
        "trials": run["trials"],
        "cases": {n: {"sha": s, "passed": n in passed} for n, s in current.items()},
    }, indent=2) + "\n")
    print(f"Baseline: {len(passed)}/{len(current)} cases must keep passing")


def check_labels(cases: dict[str, Case]) -> bool:
    answers = {n: {"error": None, "payload": perfect_answer(c.expected)} for n, c in cases.items()}
    found = {name: score_answer(case, answers[name]) for name, case in cases.items()}
    failed = [name for name, checks in found.items() if not all(c.passed for c in checks)]
    print(f"{sum(map(len, found.values()))} checks on {len(cases)} perfect answers")
    print_failures(found)
    print(f"{len(failed)} cases cannot pass with today's code, whatever the model answers")
    return not failed


def write_review(path: Path, cases: dict[str, Case]) -> None:
    rows = "".join(
        f"<section><h2>{html.escape(c.id)}</h2><p>{html.escape(c.expected['aim'])}</p>"
        f"<div><pre>{html.escape(c.text)}</pre>"
        f"<pre>{html.escape(_outline(c.expected))}</pre></div></section>"
        for c in cases.values()
    )
    path.write_text(f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Parser eval cases</title>
<style>body{{font:16px/1.5 system-ui;max-width:75rem;margin:auto;padding:1.5rem;color:#222;background:#fff}}
section{{border-top:1px solid #ccc;padding:1rem 0}}h2{{font-size:1.15rem;margin:0}}p{{margin:.2rem 0 .8rem;color:#555}}
div{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,24rem),1fr));gap:1rem}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;margin:0;padding:.8rem;background:#f5f5f3;font-size:.82rem}}</style>
<h1>Parser eval cases</h1><p>Left: what the parser reads. Right: what it must return.
To correct an answer, edit the case's .expected.json file.</p>{rows}</html>""", encoding="utf-8")


def _outline(expected: dict) -> str:
    if expected["outcome"] == "rejected":
        return "REJECTED: no profile is created"
    person, place = expected["candidate"], expected["location"]

    def works(items: list[dict], indent: str) -> list[str]:
        return [f"{indent}- {w['name']}  [{', '.join(w['skills'])}]" for w in items]

    lines = [
        f"name      {person['name']}",
        f"email     {person['email']}",
        f"phone     {person['phone']}",
        f"lives in  {', '.join(filter(None, place.values())) if place else None}",
    ]
    for role in expected["roles"]:
        lines.append(f"\nROLE {role['title']}  @ {role['organization']}")
        lines += [
            f"  {p['from']} to {'now' if p['is_current'] else p['to']}"
            f" | {p['engagement_type'] or 'engagement not stated'}"
            f" | {p['seniority'] or 'seniority not stated'}"
            for p in role["periods"]
        ] or ["  no period"]
        lines += works(role["projects"], "  ")
    lines.append("")
    if expected["projects"]:
        lines += ["PROJECTS OUTSIDE A JOB", *works(expected["projects"], "  "), ""]
    for title, items in (
        ("skills", expected["skills"]),
        ("implied skills", expected["inferred_skills"]),
        ("must not claim", expected["not_skills"]),
        ("not in projects", expected["not_in_projects"]),
        ("languages", [f"{x['name']}: {x['proficiency']}" for x in expected["languages"]]),
        ("certificates", [f"{c['name']}: {c['issuer']}" for c in expected["certifications"]]),
    ):
        if items:
            lines.append(f"{title}: {', '.join(items)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.parser_eval",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    paid = commands.add_parser("run")
    paid.add_argument("--trials", type=int, default=3)
    paid.add_argument("--concurrency", type=int, default=4)
    paid.add_argument("--only", nargs="+", metavar="CASE")
    for name in ("score", "approve", "review"):
        commands.add_parser(name).add_argument("path", type=Path)
    args = parser.parse_args(argv)
    cases = load_cases()
    if args.command == "check":
        return int(not check_labels(cases))
    if args.command == "review":
        write_review(args.path, cases)
        return 0
    if args.command == "approve":
        approve(args.path)
        return 0
    if args.command == "score":
        return report(*rescore(args.path))
    if unknown := set(args.only or []) - set(cases):
        parser.error(f"unknown cases: {', '.join(sorted(unknown))}")
    chosen = {n: c for n, c in cases.items() if not args.only or n in args.only}
    return report(*asyncio.run(run_cases(chosen, args.trials, args.concurrency)))


if __name__ == "__main__":
    sys.exit(main())
