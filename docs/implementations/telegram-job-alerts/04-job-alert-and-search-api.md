# Expose the job-alert and candidate-search endpoints

## Objective
Give the bot two clearly separated endpoints: one that accepts a Job Description and returns an alert reference, and one that answers a Candidate Search without ever reaching a Candidate.

## Source traceability
- Glossary: `CONTEXT.md` — Job Description, Job Alert, Candidate Search, Recruiter Approval.

## Scope
- `POST /api/v1/job-alerts` accepting a Job Description from either door and returning `202 Accepted` with an alert ID.
- `GET /api/v1/job-alerts/{alert_id}` reporting recipient counts and per-delivery outcomes.
- `POST /api/v1/candidate-searches` returning ranked Candidate Matches, silently.

## Non-goals
- Do not send any Telegram message from the request path.
- Do not hold a request open while an unbounded pool is scored.
- Do not accept a Job Description from an unapproved actor through either door.

## Interfaces and contracts
- `POST /api/v1/job-alerts` takes the Job Description text, the trigger source, the trigger's Telegram message reference, and the acting Telegram ID. It returns `202` with an alert ID after the recipient set is committed, never before.
- A submission whose acting Telegram ID is not an approved Recruiter is rejected with a stable client-safe code, regardless of trigger source. Channel-posting rights alone authorise nothing.
- Where a channel post is not attributable to an approved Recruiter, the deployment may configure a synthetic system recruiter as the attributed actor; absent that configuration the submission is rejected.
- `POST /api/v1/candidate-searches` accepts free text and returns the existing `CandidateMatchResponse`, including its `provisional` flag and unresolved requirements. It creates no alert, no delivery, and no message.
- `GET /api/v1/job-alerts/{alert_id}` mirrors the shape and conventions of `GET /api/v1/candidate-ingestions/{job_id}`.
- Re-submitting the same trigger message reference returns the existing alert rather than creating a second one.

## Dependencies
- Depends on: `01-identity-and-recruiter-approval.md`, `02-alert-persistence-and-schema.md`, `03-unbounded-qualified-matching.md`.
- Enables: `05-telegram-bot-service.md`.

## Applicable skills
- `fastapi`: routers, dependencies, response models, background work boundaries.
- `logging-best-practices`: request completion events and redaction.

## Implementation requirements
1. Mount both routers under the existing `/api/v1` composition behind the service credential. The bot remains the only caller.
2. Resolve and enforce Recruiter Approval in the request path, before any matching work is performed.
3. Perform matching and recipient materialisation such that `202` is returned only after the commit described in stage 02. Scoring that cannot complete within the API timeout must fail the request rather than accept an alert it did not create.
4. Make the trigger message reference the idempotency key for alert creation, so a redelivered Telegram update cannot produce a second fan-out.
5. Propagate provisional-plan and capacity refusals as distinct client-safe codes, so the bot can explain the refusal to the Recruiter.
6. Never include Candidate contact details in a job-alert response. Contact disclosure belongs to the search and profile surface, and is audited there.
7. Record a contact-view audit row whenever a response carries Candidate contact details.
8. Propagate or create request and trace IDs and persist them on the alert, matching the ingestion convention.

## Configuration and compatibility
- Add the optional synthetic system-recruiter identity for unattributable channel posts.
- Both endpoints are additive; existing routes are unchanged.

## Observability and security
- Emit one request completion event per endpoint with trigger source, approval outcome, qualifying count, alert ID, refusal code, and stage durations.
- Count alert creations, refusals by reason, and searches, separated by trigger source.
- Do not log Job Description text, Telegram ID, or Candidate contact details.

## Verification
- Contract tests for approval enforcement through both doors, including a channel post from a non-recruiter.
- A test proving a repeated trigger message reference yields one alert and one recipient set.
- A test proving a Candidate Search produces no alert or delivery rows.
- Tests for provisional and capacity refusal codes.

## Acceptance criteria
- The alerting and search intents are separately addressable, both gated by Recruiter Approval, and only the former can ever reach a Candidate.
