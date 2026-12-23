# 07 — `SEARCH_ENGINE` switch and API response

Status: ready-for-agent
Blocked by: 06

Spec: `.scratch/agentic-candidate-search/spec.md` · ADR: `docs/adr/0005-agent-written-cypher-for-candidate-search.md`

## What to build

- Build the matcher chosen by `SEARCH_ENGINE` in `core/runtime.py`. Both have the same
  `match(request)` method.
- Add `outcome` and `criteria` to `CandidateMatchResponse`, and fill the existing fields
  as the spec's "Response" table says.
- Add every new setting to `core/config.py`, `.env.example` and `compose.yaml`. The
  compose values need defaults, so an existing `.env` keeps working.
- Add a safe message for `SEARCH_AGENT_FAILED` in `api/errors.py`.

## Acceptance criteria

- [ ] With `SEARCH_ENGINE` unset, behaviour is unchanged and existing tests pass.
- [ ] "find" returns 200 with `outcome: no_criteria` and no matches.
- [ ] A search nobody passes returns `no_matches`.
- [ ] Java, mandatory and in no profile, is in `unresolvedMandatoryRequirements`, and `provisional` is true.
- [ ] The response has no personal data and no generated Cypher.
