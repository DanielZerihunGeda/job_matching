from scripts.search_eval.fixtures import CASES


def test_extended_set_has_full_jobs_with_independently_labelled_requirements():
    jobs = [case for case in CASES if case.full]
    assert len(jobs) >= 5
    for case in jobs:
        assert len(case.labels) >= 15 and len(case.anchors) >= 8
        assert all(quote.lower() in case.text.lower() for _, quote in case.labels)
        assert case.expected


def test_full_job_report_counts_slow_incomplete_and_misattributed_runs():
    from scripts.search_eval.report import full_measures

    runs = [
        {
            "case": 31,
            "seconds": seconds,
            "criteria": 20,
            "unsearched": missed,
            "wrong_employer": wrong,
            "error": error,
        }
        for seconds, missed, wrong, error in [
            (29, 0, [], None),
            (30, 1, ["a"], None),
            (60, 0, [], "SEARCH_AGENT_FAILED"),
        ]
    ]
    values, examples = full_measures(runs)
    assert values == {
        "finished": 2 / 3,
        "under30": 1 / 3,
        "unsearched": 1 / 60,
        "wrong_employer": 1,
    }
    assert set(examples) == set(values)
