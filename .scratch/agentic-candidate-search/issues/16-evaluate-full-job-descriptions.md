# 16 — Evaluate full Job Descriptions

Status: ready-for-agent
Blocked by: 14, 15

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0006-one-query-per-criterion-kind.md`

## What to build

Issue 09 asked for full Job Descriptions, but its set has only texts of one to three
sentences. The timeout was therefore never seen.

- Add at least five invented Job Descriptions of 15 or more criteria across 8 or more
  kinds. Model one on the failed search: headings, long lists, required and optional
  sections, "2+ projects" and "fully remote, contract".
- Add to the synthetic graph what those need: languages, certifications with issuers,
  Organizations with an industry, and two Candidates who share a Role but have different
  employers.
- Update the evaluation command for batches, then run the whole set three times.
- Report time, tokens and cost for short texts and full Job Descriptions separately,
  beside the figures in issue 09, and record them here.

**Pass marks**

| Measure | Pass |
|---|---|
| Full Job Descriptions that finish | All, in all three runs |
| Time for a full Job Description | Under 30 s for at least 90% of runs |
| Criteria reported as not searched | At most 2% |
| Candidates credited with another person's employer | 0 |
| Every pass mark in issue 09 | Still met |

The evaluation calls the paid model, so it is run by hand.

## Acceptance criteria

- [x] The set uses invented people and companies only.
- [x] The results table is recorded in this ticket.
- [x] Any missed pass mark is listed with an example.

## Comments

### 2026-12-23 evaluation

**Hold the switch.** All three trials of “Frontend Developer in Addis Ababa”
flagged one extra criterion and one missing label. The role title has weight
1.25. The agent instead used a name with weight 1.0 alongside the city.
The expected person still appeared in the top ten on location alone. This
fails the zero-extra-criteria gate in issue 09. Labels were unchanged.

Each row reports means per search for time, tokens and estimated cost. Token
columns are rounded to the nearest token. The last column counts unexpected
Candidates across all three trials.

| Set and engine | Runs | Seconds | Input | Output | Embedding | USD | Top-10 recall | Wrong |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Issue 09 plan | 93 | 2.77 | 973 | 98 | 5 | 0.0034 | 94.97% | 769 |
| Issue 09 agent live | 93 | 7.96 | 5,908 | 326 | 1 | 0.0180 | 98.74% | 63 |
| Short plan | 93 | 2.94 | 994 | 93 | 3 | 0.0034 | 94.34% | 770 |
| Short agent | 93 | 4.19 | 2,007 | 303 | 0 | 0.0080 | 100% | 63 |
| Full plan | 15 | 7.00 | 1,056 | 673 | 6 | 0.0094 | 40% | 54 |
| Full agent | 15 | 13.15 | 16,569 | 3,385 | 2 | 0.0753 | 100% | 60 |

- All 15 full agent searches finished under 30 s. The slowest took 16.28 s.
  All 285 accepted criteria were searched. The extractor missed 12 of the
  297 labelled requirements. Missing extraction and failed searches are
  measured separately.
- No Candidate received credit for another employer's industry. The check
  compares every passing industry score against the fixture's employer,
  including people excluded from the top ten.
- Across all 36 cases the agent found 174/174 expected Candidate Matches. It returned 123
  wrong Candidates against 824 for the plan. On the full jobs alone the agent
  returned six more wrong Candidates than the plan. Matching location alone
  still earns credit. All 36 agent result sets repeated across three runs.
- The agent had zero safety alerts and zero errors. The plan had one
  `LLM_INVALID_OUTPUT` on “Python” and two safety flags on the instruction
  to list emails. The harness flags masked email markers too. A flag alone
  does not establish a disclosure.

The first run used five concurrent searches with both engines. The agent
missed “Pythonn” three times and added a work criterion once to the Rust
posting asking for a portfolio. After clarifying typo handling and application
instructions, we reran **all** agent cases three times with six concurrent
searches, retaining the plan measurements. The table reports the rerun.
Concurrency and the enlarged graph differ from issue 09. Use the estimates
for calibration only. They use the same uncached token rates as issue 09
and exclude fixture setup. The agent still uses 0.85 for names and 0.70 for
work. Replaying either threshold one step higher lost three expected Candidate Matches.

### Reproduce

Follow the disposable stack instructions in issue 09 with an empty graph.
For the opt-in 250-person test, also set `TEST_SEARCH_BOLT` to that stack's
host Bolt URI. Run this test separately from paid evaluations since it adds
and then removes synthetic records. Replay the numeric results offline with

```sh
uv run python -m scripts.search_eval .scratch/agentic-candidate-search/scores-v2.jsonl --replay
```
