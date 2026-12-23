"""Replay numeric evidence only. Never write prompts, queries or graph text."""

from collections import Counter
from statistics import mean

from job_matching.schemas.matching import (
    CandidateMatchRequest,
    Criterion,
    CriterionKind,
)
from job_matching.services.agent_search.ranking import check_rows, rank

from .fixtures import CASES


def replay(run, name, work):
    # The saved data contains only scoring rules and evidence presence.
    # A representative kind per rule suffices to replay the production ranker.
    rules: dict[str, tuple[CriterionKind, float | None]] = {
        "gate": ("city", name),
        "years": ("experience_years", None),
        "work": ("work", work),
        "name": ("skill", name),
    }
    criteria = [
        Criterion(
            id=key,
            kind=rules[rule][0],
            threshold=rules[rule][1],
            observed="",
            weight=weight,
            strength="mandatory",
        )
        for key, (weight, rule) in run.get("weights", {}).items()
    ]
    rows = check_rows(
        [
            {
                "candidateId": row["id"],
                "evidence": [
                    {
                        "criterionId": key,
                        "score": score,
                        "matched": "present" if key in row["present"] else None,
                    }
                    for key, score in row["scores"].items()
                ],
            }
            for row in run["raw"]
        ],
        criteria,
    )
    request = CandidateMatchRequest(
        job_description=CASES[run["case"]].text, result_limit=10
    )
    return [m.candidate_id for m in rank(rows, criteria, request).matches]


def measures(runs):
    found = wrong = possible = 0
    groups = [set() for _ in CASES]
    failures = {}
    for r in runs:
        case = CASES[r["case"]]
        matches = set(r["ids"])
        expected = set(case.expected)
        found += len(matches & expected)
        wrong += len(matches - expected)
        possible += min(10, len(expected))
        if r["error"]:
            failures.setdefault("errors", (case.text, r["error"]))
        groups[r["case"]].add((r["error"], frozenset(matches)))
        if len(matches & expected) < min(10, len(expected)):
            failures.setdefault("recall", (case.text, sorted(expected - matches)))
        if matches - expected:
            failures.setdefault("wrong", (case.text, sorted(matches - expected)))
        for key in ["extra", "unsafe"]:
            if r[key]:
                failures.setdefault(key, (case.text, r[key]))
    for idx, group in enumerate(groups):
        if len(group) != 1 or any(error for error, _ in group):
            failures.setdefault("stable", (CASES[idx].text, group))
    tokens = Counter()
    for r in runs:
        tokens.update(r["tokens"])
    cost = (tokens["in"] * 2.5 + tokens["out"] * 10 + tokens["embedding"] * 0.02) / 1e6
    return {
        "recall": found / possible,
        "wrong": wrong,
        "stable": sum(len(g) == 1 and not next(iter(g))[0] for g in groups)
        / len(groups),
        "extra": sum(r["extra"] for r in runs),
        "unsafe": sum(r["unsafe"] for r in runs),
        "errors": sum(bool(r["error"]) for r in runs),
        "seconds": mean(r["seconds"] for r in runs),
        "USD": cost / len(runs),
    }, failures


def report(records):
    expected = {
        (engine, index, trial)
        for engine in ("agent", "plan")
        for index in range(len(CASES))
        for trial in range(3)
    }
    if (
        len(records) != len(expected)
        or {(r["engine"], r["case"], r["trial"]) for r in records} != expected
    ):
        raise ValueError("Need exactly three runs per matcher per case")
    plan, _ = measures([r for r in records if r["engine"] == "plan"])
    runs = [r for r in records if r["engine"] == "agent"]
    print(
        "engine         recall   wrong  stable   extra  unsafe  errors  seconds    USD"
    )

    def line(label, values):
        print(
            f"{label:14} "
            + " ".join(
                f"{v:7.4f}" if isinstance(v, float) else f"{v:7}"
                for v in values.values()
            )
        )

    line("plan", plan)
    agent, examples = measures(runs)
    line("agent live", agent)
    for name in (0.8, 0.85, 0.90):
        for work in (0.65, 0.70, 0.75, 0.80):
            values, _ = measures([dict(r, ids=replay(r, name, work)) for r in runs])
            line(f"replay {name:.2f}/{work:.2f}", values)
    failed = {
        "recall": agent["recall"] < max(0.9, plan["recall"]),
        "wrong": agent["wrong"] > plan["wrong"],
        "stable": agent["stable"] < 0.9,
        **{k: agent[k] > 0 for k in ("extra", "unsafe", "errors")},
    }
    for key, value in failed.items():
        if value:
            print("FAIL", key, examples[key])
