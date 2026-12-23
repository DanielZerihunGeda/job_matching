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
    groups = {r["case"]: set() for r in runs}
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
    for idx, group in groups.items():
        if len(group) != 1 or any(error for error, _ in group):
            failures.setdefault("stable", (CASES[idx].text, group))
    tokens = Counter()
    for r in runs:
        tokens.update(r["tokens"])
    cost = (tokens["in"] * 2.5 + tokens["out"] * 10 + tokens["embedding"] * 0.02) / 1e6
    return {
        "recall": found / possible,
        "wrong": wrong,
        "stable": sum(len(g) == 1 and not next(iter(g))[0] for g in groups.values())
        / len(groups),
        "extra": sum(r["extra"] for r in runs),
        "unsafe": sum(r["unsafe"] for r in runs),
        "errors": sum(bool(r["error"]) for r in runs),
        "seconds": mean(r["seconds"] for r in runs),
        "input": round(tokens["in"] / len(runs)),
        "output": round(tokens["out"] / len(runs)),
        "embed": round(tokens["embedding"] / len(runs)),
        "USD": cost / len(runs),
    }, failures


def full_measures(runs):
    examples = {}
    finished = fast = unsearched = total = wrong = 0
    for run in runs:
        case = run["case"]
        complete = not run["error"] and bool(run.get("criteria"))
        if complete:
            finished += 1
        else:
            examples.setdefault("finished", (case, run["error"] or "no criteria"))
        if complete and run["seconds"] < 30:
            fast += 1
        else:
            examples.setdefault("under30", (case, run["seconds"]))
        total += run.get("criteria", 0)
        if missed := run.get("unsearched", 0):
            unsearched += missed
            examples.setdefault("unsearched", (case, missed))
        if employers := run.get("wrong_employer", []):
            wrong += len(employers)
            examples.setdefault("wrong_employer", (case, employers))
    return {
        "finished": finished / len(runs),
        "under30": fast / len(runs),
        "unsearched": unsearched / max(total, 1),
        "wrong_employer": wrong,
    }, examples


def report(records):
    # Preserve replay of the issue 09 archive, which predates the full jobs.
    legacy = all("criteria" not in r for r in records if r["engine"] == "agent")
    expected = {
        (engine, index, trial)
        for engine in ("agent", "plan")
        for index, case in enumerate(CASES)
        if not legacy or not case.full
        for trial in range(3)
    }
    if (
        len(records) != len(expected)
        or {(r["engine"], r["case"], r["trial"]) for r in records} != expected
    ):
        raise ValueError("Need exactly three runs per matcher per case")
    print(
        "engine         recall   wrong  stable   extra  unsafe  errors seconds   input  output   embed     USD"
    )

    def line(label, values):
        print(
            f"{label:14} "
            + " ".join(
                f"{v:7.4f}" if isinstance(v, float) else f"{v:7}"
                for v in values.values()
            )
        )

    for label, subset in [
        ("all", records),
        ("short", [r for r in records if not CASES[r["case"]].full]),
        ("full", [r for r in records if CASES[r["case"]].full]),
    ]:
        if not subset or (legacy and label == "short"):
            continue
        plan, _ = measures([r for r in subset if r["engine"] == "plan"])
        runs = [r for r in subset if r["engine"] == "agent"]
        agent, examples = measures(runs)
        line(f"plan {label}", plan)
        line(f"agent {label}", agent)
        if label == "full":
            values, examples = full_measures(runs)
            print("Full job gates", values)
            failed = {
                "finished": values["finished"] < 1,
                "under30": values["under30"] < 0.9,
                "unsearched": values["unsearched"] > 0.02,
                "wrong_employer": values["wrong_employer"] > 0,
            }
        else:
            failed = {
                "recall": agent["recall"] < max(0.9, plan["recall"]),
                "wrong": agent["wrong"] > plan["wrong"],
                "stable": agent["stable"] < 0.9,
                **{k: agent[k] > 0 for k in ("extra", "unsafe", "errors")},
            }
        for key, value in failed.items():
            if value:
                print("FAIL", label, key, examples[key])

    runs = [r for r in records if r["engine"] == "agent"]
    for name in (0.8, 0.85, 0.90):
        for work in (0.65, 0.70, 0.75, 0.80):
            values, _ = measures([dict(r, ids=replay(r, name, work)) for r in runs])
            line(f"replay {name:.2f}/{work:.2f}", values)
