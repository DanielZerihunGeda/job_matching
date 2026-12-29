# Parser eval

Checks what the CV parser gets right, on plain text. It stops at `ParsedProfile`, so it
never opens PostgreSQL or Neo4j and never matches entities between CVs.

```bash
uv run python -m scripts.parser_eval check            # free: labels and our own code
uv run python -m scripts.parser_eval run              # PAID: 23 cases x 3 trials
uv run python -m scripts.parser_eval score RUN_FOLDER # free: same answers, today's code
uv run python -m scripts.parser_eval approve RUN_FOLDER
uv run python -m scripts.parser_eval review cases.html
```

`check` exits 1 while some case cannot pass whatever the model answers. `run` and
`score` exit 0 when the gate passes, 1 when a case that passed in the baseline now
fails, and 2 when there is no verdict (no baseline, missing answers, or a partial run).

## Cases

`cases/NAME.txt` is the CV. `cases/NAME.expected.json` is the answer. All people are invented.

`cases/failed_cases/` holds 15 more cases that `gpt-4o` failed. `check` and `run` skip them, but
the tests still verify their labels.

- `"A|B"` accepts either spelling.
- `about` lists words, any of which must appear in the project's name or description.
- `skills` need not repeat a skill already listed under a project.
- `inferred_skills` must be found and marked `inferred`.
- `not_skills` must not be claimed. `not_in_projects` must not appear in project wording.
- Dates match by prefix: `2018` accepts any day in 2018.

## Results

Each run gets a new folder in `runs/`, and nothing is overwritten.

| File | Holds |
|---|---|
| `answers.jsonl` | The model's raw answer per case and trial |
| `checks.jsonl` | One line per check: case, trial, field, item, expected, actual, passed |
| `summary.csv` | Pass rate per field and per case |
| `run.json` | Model, versions, commits, a hash of every case, and the gate's verdict |
