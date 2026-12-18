# Complete admin visibility and end-to-end verification

## Objective
Make an alert run explicable after the fact from metrics and the status endpoint alone, and prove the whole path from a channel post to a Candidate's inbox works before it is used on real people.

## Source traceability
- Glossary: `CONTEXT.md` — Job Alert, Alert Delivery, Unreachable, Provisional Plan.
- Prior art: `docs/candidate_ingestion_release_checklist.md` and the existing `/health/metrics` surface.

## Scope
- Consolidated metrics for approval, alerting, and delivery.
- End-to-end verification across bot, API, matcher, and dispatcher.
- A release checklist for the feature.

## Non-goals
- Do not add bot admin commands for querying alert runs. Administration lives in the API.
- Do not build a dashboard or alerting rules; expose the metrics they would consume.

## Interfaces and contracts
- All counters, gauges, and histograms defined in stages 01 through 06 are exposed through the existing `/health/metrics` endpoint, with no new surface.
- `GET /api/v1/job-alerts/{alert_id}` is the per-run view: recipient count, per-delivery outcomes, refusal reason if any, and the threshold and coverage floor actually applied.
- Readiness must not depend on Telegram availability. The API stays ready when the bot is down.

## Dependencies
- Depends on: all preceding stages.
- Enables: release.

## Applicable skills
- `logging-best-practices`: event completeness and redaction review.

## Implementation requirements
1. Verify every metric named in earlier stages is registered and exported, with consistent labels for outcome and trigger source.
2. Export the score-distribution histogram from stage 03 prominently. The configured alert threshold cannot be tuned without it, and its correct value is not knowable in advance.
3. Run an end-to-end test on a disposable channel and a disposable bot: ingest candidates, post a job description, and confirm the expected candidates and only those receive a message.
4. Verify the negative paths end to end: a non-recruiter channel post, a provisional job description, an oversized pool, and a blocked recipient.
5. Audit every log statement added by this feature for Telegram IDs, contact details, and job-description text before release.
6. Write the release checklist covering migrations, new settings, the admin credential, bot admin rights on the channel, and rollback.

## Configuration and compatibility
- Document all new settings in the environment template with defaults and their effect on alert volume.

## Observability and security
- Confirm contact-view audit rows are written on every disclosure path and are queryable by recruiter.
- Confirm approval transitions are auditable and attributable to an admin caller.

## Verification
- The end-to-end scenarios above, plus a rehearsal of a restart during a large fan-out.
- A review pass confirming no Job Description content exists at rest anywhere in PostgreSQL.

## Acceptance criteria
- An operator can answer, from the API and metrics alone: what went out, to whom, why each recipient qualified, and why anyone who did not receive it did not.
