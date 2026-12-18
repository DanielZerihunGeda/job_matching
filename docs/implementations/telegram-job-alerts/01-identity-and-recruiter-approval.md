# Introduce role identity and recruiter approval

## Objective
Give the platform its first notion of who is acting, so that triggering a Job Alert and viewing Candidate contact details are gated by Recruiter Approval rather than by possession of the single shared service credential.

## Source traceability
- Glossary: `CONTEXT.md` — Recruiter, Recruiter Approval, Candidate.
- ADR: `docs/adr/0002-full-profile-disclosure-to-approved-recruiters.md`.

## Scope
- A second authentication tier for administrative callers, distinct from the existing service credential.
- Persistent bot-user records carrying Telegram ID, role, and approval state.
- Admin endpoints to list applications and approve, reject, or revoke a Recruiter.

## Non-goals
- Do not build recruiter self-serve onboarding, organisation identity, or seat management.
- Do not add per-recruiter API credentials; the bot remains the only caller acting on a Recruiter's behalf.
- Do not gate Candidate ingestion behind any role. Candidate access stays open.

## Interfaces and contracts
- `GET /api/v1/admin/recruiters?status=pending` lists applications.
- `POST /api/v1/admin/recruiters/{telegram_id}/approve`, `.../reject`, `.../revoke` transition one record and are idempotent per target state.
- Approval state is `pending | approved | rejected | revoked`. Only `approved` authorises Job Alert triggering, Candidate Search, and contact disclosure.
- Role and Candidate identity are independent: the same Telegram ID may hold an approved Recruiter record and a Candidate profile simultaneously.

## Dependencies
- Depends on: existing `security/auth.py` service-identity dependency and the `candidate_ingestion` schema.
- Enables: `02-alert-persistence-and-schema.md`, `04-job-alert-and-search-api.md`, `05-telegram-bot-service.md`.

## Applicable skills
- `fastapi`: dependency composition, router mounting, response schemas.
- `logging-best-practices`: administrative audit events and redaction.

## Implementation requirements
1. Add an admin credential setting separate from the service credential, and an admin dependency that resolves to a distinct caller identity. Reuse the constant-time comparison already used for service auth.
2. The admin credential must be required in staging and production, validated at settings load in the same place the embedding API key is validated.
3. Add a `bot_users` table in the `candidate_ingestion` schema keyed by Telegram ID, holding role, approval state, timestamps, and the admin caller that last transitioned it.
4. Model transitions as an explicit state machine. Reject illegal transitions with a stable client-safe code rather than silently succeeding.
5. Approval state changes must be append-only in an audit sense: record who transitioned, when, and to what, so a revocation can be reconstructed later.
6. Expose a single internal helper that answers "is this Telegram ID an approved Recruiter?" for use by the API layer. No caller should read approval state directly.
7. A pending, rejected, or revoked user is authorised for nothing beyond Candidate behaviour.

## Configuration and compatibility
- Add the admin credential and the admin caller identity to settings.
- The migration is additive. No existing table or endpoint changes behaviour.

## Observability and security
- Emit one audit event per approval transition with admin caller, target Telegram ID, previous state, and new state.
- Count transitions by resulting state; gauge pending applications.
- Never log the admin credential. Treat approval audit events as security telemetry.

## Verification
- Contract tests for each transition, including illegal transitions and idempotent repeats.
- Tests proving the service credential cannot reach admin endpoints and the admin credential cannot reach ingestion endpoints.
- A test proving one Telegram ID can be both an approved Recruiter and a Candidate.

## Acceptance criteria
- Administrative approval is reachable only with the admin credential, is audited, and is the single source of truth for Recruiter authorisation.
