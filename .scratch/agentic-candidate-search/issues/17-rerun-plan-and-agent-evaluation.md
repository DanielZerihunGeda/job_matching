# 17 — Rerun the plan (v1) and agent (v2) evaluation

Status: ready-for-human
Follows: 16

In this ticket **v1 is the `plan` matcher** and **v2 is the batched agent**. The names are
not used in the code. `scores-v2.jsonl` is the earlier run of issue 16, holding both engines.

## Result

**Hold the switch.** v2 beats v1 on finding the right Candidates, though the full-job gap is
overstated by a fixture fault (see "Why v1 scored lower"). v2 also misses two pass marks:
extra criteria (0 allowed) and criteria not searched (at most 2%).

Run on 2026-12-27 at commit `05fd63b`: 36 searches × 3 trials × 2 engines = 216 records in
`scores-v3.jsonl`. Six concurrent searches, result limit 10, thresholds 0.85 name / 0.70 work.
Estimated cost USD 2.32. Invented people only.

| Measure | v1 plan | v2 agent |
|---|---:|---:|
| Expected found in top 10, all | 157/174 (90.2%) | 174/174 (100%) |
| – 31 short searches | 151/159 (95.0%) | 159/159 (100%) |
| – 5 full Job Descriptions | 6/15 (40%) | 15/15 (100%) |
| Wrong Candidates returned, all (short / full) | 823 (769 / 54) | 123 (63 / 60) |
| Same Candidates in all three trials | 31/36 | 36/36 |
| Extra criteria flagged | 76 | 3 |
| Safety flags | 0 | 0 |
| Errors | 1 | 0 |
| Mean seconds, all (short / full) | 3.84 (3.43 / 6.40) | 5.23 (3.96 / 13.09) |
| Slowest search, seconds | 11.2 | 36.2 |
| Mean USD, all (short / full) | 0.0043 (0.0035 / 0.0092) | 0.0172 (0.0081 / 0.0742) |

Full Job Description gates for v2:

| Gate | Pass | Result |
|---|---|---|
| Finished | All | 15/15, pass |
| Under 30 s | 90% | 14/15 (93.3%), pass |
| Criteria not searched | At most 2% | 9/285 (3.2%), **fail** |
| Credited with another's employer | 0 | 0, pass |

## Failed cases

Case numbers are positions in `CASES`, from 0.

### v2 agent

- **18, "Frontend Developer in Addis Ababa", all trials:** one extra criterion and one missing
  label. Same failure as issue 16. The expected `b` is returned.
- **33, full Backend Developer job, trial 2 only:** 9 of 20 criteria were not searched and it
  took 36.2 s. The other trials took 10.9 s and 15.2 s with every criterion searched. The
  expected `c` still came first. The 25 s batch limit is a likely cause, but the saved scores
  do not record why a batch stopped, so this is unconfirmed. Issue 16 had no such case.
- **Wrong Candidates:** cases 15, 16, 18, 22, 23 and 31–35 return four each per trial, and
  case 2 ("JS") one. Issue 09 found that a location match alone earns credit.

### v1 plan

- **13, "C#":** expected `l` never found.
- **2, "JS":** 4 of 6 expected hits.
- **6, "Python":** trial 2 failed with `LLM_INVALID_OUTPUT`, losing 3 of 9 hits.
- **32, 33, 35, full Job Descriptions:** no Candidates returned in any trial.
- **Different Candidates between trials:** cases 1, 2, 6, 17 and 23.
- **Searches with no right answer (25, 26, 27, 29):** ten Candidates returned every time.

## Why v1 scored lower

**The eval understates v1 on full Job Descriptions.** 9 of its 17 missed hits are cases 32, 33
and 35, where the location filter excluded everyone. v1 resolves a combined city and country
through the alias catalog, giving `country:ET` and `city:ET:AA:addis-ababa`. Production ingestion
writes those same keys, but `seed()` writes `country:ethiopia` and `city:addis ababa`. v2
compares names, so it is unaffected. Do not use the 40% full-job recall to judge v1 until the
fixture is fixed and rerun. Issue 16 has the same problem.

Causes in v1 itself:

- **Padding:** `_score` keeps Candidates scoring 0 when the threshold is 0. That is 415 of its 823
  wrong Candidates. `rank` in v2 requires a score above 0.
- **Weak matches:** the other 408 scored above 0. v1 counts any similarity, while v2 zeroes
  anything below 0.85 for names or 0.70 for work.
- **Symbols are lost:** `normalize_text` turns both "C#" and "C++" into "c", so the skill is
  ambiguous and dropped. All scores are then 0 and ties sort by id, so C++ found `h` by luck and
  C# missed `l`. In total 9 of v1's 157 hits scored 0.
- **Extraction:** it flagged 76 extra criteria against 3, and one "Python" trial gave invalid output.

## Compared with issue 16

| | v1 then | v1 now | v2 then | v2 now |
|---|---:|---:|---:|---:|
| Recall | 89.7% | 90.2% | 100% | 100% |
| Wrong | 824 | 823 | 123 | 123 |
| Mean seconds | 3.50 | 3.84 | 5.44 | 5.23 |
| Criteria not searched, full jobs | n/a | n/a | 0% | 3.2% |

## Not covered

The 15 CVs in `scripts/parser_eval/cases/failed_cases` were not part of this run. They are
parser cases with no searches or expected Candidates. This run seeds finished profiles, so it
says nothing about Candidates whose CV was parsed badly.

## Reproduce

Setup is in issue 09. Use `docker compose -p candidate-eval down -v` to remove the data too.
Replay is free:

```sh
uv run python -m scripts.search_eval .scratch/agentic-candidate-search/scores-v3.jsonl --replay
```
