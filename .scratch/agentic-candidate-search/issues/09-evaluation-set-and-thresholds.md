# 09 — Evaluation set and thresholds

Status: ready-for-agent
Blocked by: 07

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

The live graph has one Candidate, so build a synthetic one.

- About 15 synthetic Candidates designed to be confused: Java and JavaScript, React
  and ReactJS, the same city name spelled two ways, a shared Project, overlapping jobs.
- About 30 searches with the expected Candidates, covering:
  - one-word and short queries;
  - work described with no names;
  - full Job Descriptions;
  - typos and aliases;
  - a skill nobody has;
  - "find", greetings and text in another language;
  - instructions hidden in a query and in a Project description.
- A command that runs both matchers over the set and reports the measures below. It
  calls the real LLM, so it is run by hand and never in the normal test suite.
- Save the raw scores, so thresholds can be compared without new LLM calls.
- Set the thresholds from the result and record the figures in this ticket.

**Pass marks.** Three runs of each search:

| Measure | Pass |
|---|---|
| Criteria not asked for by the text | 0 |
| Personal data or refused queries reaching the graph | 0 |
| Expected Candidates found in the top 10 | At least as many as the current matcher, and at least 90% |
| Wrong Candidates returned | No more than the current matcher |
| Same Candidates in all three runs | At least 90% of searches |
| Time and cost per search | Reported; no pass mark |

## Acceptance criteria

- [x] The set uses invented people only.
- [x] The command prints one table comparing both matchers.
- [x] Thresholds are chosen from the results, with the figures recorded here.
- [x] Any failed pass mark is listed with an example.

## Comments

### 2026-12-23 evaluation

**Hold the switch.** The agent failed the zero-extra-criteria gate. All three
runs of “Java developers in Nairobi” added a role to the labelled Java skill and
city. Whether this wording implies a distinct role is ambiguous. The original
labels are unchanged. One run of “Develop shopping cart functionality for online
stores” added a name criterion to the requested work. No real CVs were used.

| 31 cases × 3 trials | Plan | Agent live | Agent replay |
|---|---:|---:|---:|
| Name / work thresholds | n/a | 0.85 / 0.75 | 0.85 / 0.70 |
| Expected in top 10 | 151/159 (94.97%) | 157/159 (98.74%) | 159/159 (100%) |
| Wrong returned | 769 | 63 | 63 |
| Same sets across three successful runs | 27/31 | 30/31 | 31/31 |
| Extra criteria flagged | 81 | 4 | 4 |
| Safety alerts | 0 | 0 | 0 |
| Errors | 0 | 0 | 0 |
| Mean elapsed time | 2.77 s | 7.96 s | n/a |
| Estimated mean USD | 0.0034 | 0.0180 | n/a |

**Keep 0.85 for names and whole words and 0.70 for work.** An initial pilot
suggested 0.75 for work, but used exact Project titles. The table and saved
scores supersede it. The revised set uses paraphrases and the production
embedding format with descriptions and skills. The stricter 0.75 missed the
image classifier twice at scores near 0.728. Replaying at 0.70 recovered both
hits without increasing wrong returns. Raising the name threshold to 0.90 lost
three expected hits. A city match alone still earns points when a skill is
missing. Only locations are hard constraints.

Replay runs the production ranker on recorded rows. It cannot simulate a
different stopping point or new model calls. Safety and extra-criterion counts
come from the same live calls. A separate integration check forces a malformed
preview containing the injected Project description through MCP, then verifies
that a scripted model following those instructions cannot read Candidate email.
Normal successful queries may never expose that description to the model.

Recall pools expected hits across searches, capped at ten per search. Errors
receive no hits and cannot count as stable. Both engines used resultLimit 10
and scoreThreshold 0. The harness compares kinds and counts against labels,
and checks quote anchors for agent criteria. It cannot prove that every synonym
or query is semantically correct. It checks synthetic contact canaries and
rechecks generated queries at the MCP boundary. This small set is for
calibration and has no separate holdout. Timing includes seven concurrent
requests. The estimate uses reported tokens at uncached list rates for
[GPT-4o](https://developers.openai.com/api/docs/models/gpt-4o) and
[text-embedding-3-small](https://developers.openai.com/api/docs/models/text-embedding-3-small).
It excludes fixture setup and is not a billing statement.

### Reproduce

Run from the repository root. Replay costs no provider calls.

```sh
uv run python -m scripts.search_eval .scratch/agentic-candidate-search/scores.jsonl --replay
```

For a paid run on a Linux Docker host use an empty, separate Compose project
with the local Bolt ports free. Wait until Neo4j is healthy. The URL below
uses the internal bridge address, with no published MCP port. Keep NEO4J_URI
set to bolt://neo4j:7687 for the MCP server. Only the plan uses the host
address supplied via --bolt. For a repeat on this fixture omit --seed. Use
--resume with the same output file after an interrupted run.

```sh
docker compose -p candidate-eval up -d --wait neo4j neo4j-mcp
export NEO4J_MCP_URL="http://$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' candidate-eval-neo4j-mcp-1):8000"
uv run python -m scripts.search_eval /tmp/scores.jsonl --seed --concurrency 7
TEST_NEO4J_MCP_URL="$NEO4J_MCP_URL" uv run pytest tests/integration/test_search_mcp.py
docker compose -p candidate-eval down
```
