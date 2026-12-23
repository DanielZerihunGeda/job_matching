"""Replay numeric evidence only. Never write prompts, queries or graph text."""

from collections import Counter
from statistics import mean

from .fixtures import CASES


def replay(run, name, work):
    thresholds = {"name": name, "gate": name, "years": 0, "work": work}
    ranked = []
    for row in run["raw"]:
        points = coverage = 0.0
        for key, (weight, kind) in run["weights"].items():
            score = row["scores"][key]
            if score < thresholds[kind]:
                score = 0
            if kind == "gate" and not score:
                break
            points += weight * score
            if key in row["present"]:
                coverage += weight
        else:
            if points:
                ranked.append((-points, -coverage, row["id"]))
    return [item[2] for item in sorted(ranked)[:10]]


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
