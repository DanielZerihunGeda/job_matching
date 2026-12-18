# Persist alerts, deliveries, and contact-view audit

## Objective
Give a Job Alert a durable record and each Alert Delivery its own row, so that a fan-out interrupted by a restart resumes without double-sending, and so that "why did this Candidate receive this?" and "which Recruiter saw this contact detail?" are answerable from the authority store.

## Source traceability
- Glossary: `CONTEXT.md` — Job Alert, Alert Delivery, Unreachable.
- ADR: `docs/adr/0001-postgresql-authority-and-neo4j-outbox.md`, `docs/adr/0002-full-profile-disclosure-to-approved-recruiters.md`.

## Scope
- Tables for job alerts, per-candidate deliveries, and recruiter contact views.
- Claim, lease, and terminal-state semantics for deliveries, following the ingestion jobs pattern.
- The candidate-reachability record that makes Unreachable durable.

## Non-goals
- Do not persist Job Description text or any derivative of it. A Job Alert stores its trigger reference and its outcome, never its content.
- Do not build the dispatcher; this stage is schema and repository only.
- Do not project any of this into Neo4j.

## Interfaces and contracts
- A job alert row records: alert ID, trigger source (channel post or recruiter submission), the Telegram message reference of the trigger, the acting Recruiter, the threshold applied, the resolved pool size, and lifecycle state.
- An alert delivery row records: alert ID, candidate ID, state, attempt count, lease owner and expiry, terminal outcome, and the match rationale summary needed to answer "why did I get this?".
- `(alert_id, candidate_id)` is unique. This constraint, not application logic, is what guarantees a Candidate is addressed at most once per Job Alert.
- Terminal delivery outcomes are `sent | unreachable | failed | skipped`.
- Candidate reachability is a durable property of the Candidate, not of one delivery: once marked Unreachable, later alerts skip without attempting.

## Dependencies
- Depends on: `01-identity-and-recruiter-approval.md`.
- Enables: `06-alert-dispatch-worker.md`, `07-observability-and-verification.md`.

## Applicable skills
- `jobs`: claim, lease, attempt, and retry semantics.
- `logging-best-practices`: redaction of identity anchors.

## Implementation requirements
1. Add the migration additively in the `candidate_ingestion` schema, following the existing jobs and attempts table conventions for leases, attempt counts, and status events.
2. Enforce `(alert_id, candidate_id)` uniqueness at the database level.
3. Delivery claiming must mirror `PostgresIngestionRepository.claim_jobs`: bounded batch, owner-stamped lease, expiry, and safe reclaim of expired leases.
4. Store the match rationale summary on the delivery row at creation time, derived from `match_summary`. It must not require re-running the matcher to reconstruct.
5. Record candidate reachability so it survives the alert that discovered it, and expose a predicate the dispatcher consults before attempting a send.
6. Add a contact-view audit table recording which Recruiter viewed which Candidate's contact details and when. Writes are append-only.
7. Materialise the full recipient set at alert creation, in one transaction, before any send is attempted. A partially materialised alert must be indistinguishable from one that never started.
8. Persist the threshold and coverage floor actually applied to each alert, so a past fan-out remains explicable after the configured values change.

## Configuration and compatibility
- Add delivery batch size, lease duration, and maximum attempt settings alongside the existing worker settings.
- The migration is additive and does not alter ingestion tables.

## Observability and security
- Gauge deliveries by state and alerts by lifecycle state.
- Never log Telegram ID, candidate contact details, or Job Description content in delivery events. Telegram ID remains an identity anchor, never a credential.
- Treat contact-view audit rows as security telemetry with their own access and retention controls.

## Verification
- Integration tests proving a delivery cannot be duplicated for a candidate within one alert, under concurrent claim attempts.
- Tests proving expired leases are reclaimed and attempt counts advance.
- A test proving a failure mid-materialisation leaves no partial recipient set.

## Acceptance criteria
- A fan-out killed at any point can be resumed with no candidate receiving a second message and none silently dropped, and no Job Description content exists at rest.
