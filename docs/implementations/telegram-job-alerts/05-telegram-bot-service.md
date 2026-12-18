# Build the Telegram bot service

## Objective
Reintroduce the bot as a separate service that presents a Candidate interface to everyone, a Recruiter interface to approved users, and forwards Job Descriptions from both the dedicated channel and Recruiter submissions into one endpoint.

## Source traceability
- Glossary: `CONTEXT.md` — Candidate, Recruiter, Job Description, Candidate Search.
- Prior art: the removed `bot/` package at commit `2b0a08b^`, for handler structure and bilingual copy only.

## Scope
- A bot-only service, added to `compose.yaml`, talking to the API over HTTP with the service credential.
- Channel post handling for the dedicated Job Description channel, where the bot is an admin.
- Role-aware private-chat interfaces: CV upload for Candidates, Job Description submission and Candidate Search for approved Recruiters.
- The pre-upload disclosure acknowledgement required by ADR 0002.

## Non-goals
- Do not use a user-account client or a phone-login session. The bot's own connection is the only transport.
- Do not read channel history; the Bot API cannot, and nothing in this design requires it.
- Do not import the `job_matching` package or connect to PostgreSQL or Neo4j directly.
- Do not implement recruiter self-serve approval; the bot collects an application and reports state.

## Interfaces and contracts
- The bot authenticates to the API with the service credential and passes the acting Telegram ID as data. Telegram ID is an identity anchor, never a credential.
- A private-chat document from any user starts Candidate ingestion, gated on the disclosure acknowledgement.
- A private-chat Job Description from an approved Recruiter calls the job-alert endpoint; free-text search calls the candidate-search endpoint. An unapproved user gets neither.
- A post in the dedicated channel calls the job-alert endpoint with the channel trigger source and the posting user's Telegram ID.
- Message edits in the channel are ignored and reported to the admin surface. Deletions do nothing; sent messages are never recalled.
- Long polling is the transport for the first release; the design must not preclude a later webhook deployment.

## Dependencies
- Depends on: `04-job-alert-and-search-api.md`.
- Enables: `06-alert-dispatch-worker.md`, `07-observability-and-verification.md`.

## Applicable skills
- `logging-best-practices`: event structure, redaction, and rate-limit telemetry.

## Implementation requirements
1. Add the service to `compose.yaml` on the backend network with the shared hardening defaults already applied to `api`. It needs no database access.
2. Resolve the acting user's role on every private-chat interaction and present only the interface that role authorises. An approved Recruiter who is also a Candidate must be able to reach both.
3. Present the disclosure acknowledgement before a Candidate's first upload, record acceptance, and refuse ingestion without it.
4. On approval, send the Recruiter the approved message and the Recruiter interface. On revocation, revert them to the Candidate interface.
5. Render Candidate Search results with a visible caveat naming unresolved mandatory requirements whenever the response is provisional.
6. Render job-alert refusals in terms a Recruiter can act on: what could not be resolved, or that the pool was too large to alert safely.
7. Treat every API call as fallible. A failed call must produce a clear message to the user and must never leave the user believing an alert went out.
8. Restart safety is the API's responsibility, not the bot's. The bot holds no queue of pending work.

## Configuration and compatibility
- Add bot token, dedicated channel identifier, API base URL, service credential, admin Telegram ID, and request timeouts.
- Existing environment templates gain these values; no existing setting changes meaning.

## Observability and security
- Emit one event per handled update with update kind, resolved role, endpoint called, outcome, and duration.
- Count updates by kind and outcome; count authorisation refusals.
- Never log message text, document bytes, Telegram ID, or the bot token.

## Verification
- Tests with a faked Telegram transport covering: candidate upload, unapproved user attempting search, approved recruiter submitting a job description, channel post ingress, and an edited channel post.
- A test proving a channel post from a non-recruiter does not create an alert.
- A test proving ingestion is refused without the disclosure acknowledgement.

## Acceptance criteria
- Both Job Description doors reach one endpoint, role determines the interface, and no interaction can trigger an alert without Recruiter Approval.
