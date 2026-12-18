# Implement the restart-safe alert dispatch worker

## Objective
Deliver every Alert Delivery exactly once, at Telegram's pace, surviving restarts, rate limits, and blocked recipients, without ever capping how many Qualifying Candidates are reached.

## Source traceability
- Glossary: `CONTEXT.md` — Alert Delivery, Qualifying, Unreachable.
- Prior art: `src/job_matching/workers.py` for claim, lease, backoff, and drain semantics.

## Scope
- A worker loop claiming delivery leases and sending direct messages.
- The failure taxonomy: rate limited, blocked, never-initiated, transient, permanent.
- Message composition: verbatim forwarding of the source post plus a factual rationale line, bilingual.

## Non-goals
- Do not cap, throttle, or de-duplicate alerts per Candidate for product reasons. Withholding a qualifying job from an opted-in Candidate is a defect, not spam control.
- Do not compose Job Description prose with an LLM. The Candidate must always see the real posting.
- Do not attempt to recall, edit, or delete messages already sent.

## Interfaces and contracts
- The worker claims a bounded batch of pending deliveries under a lease, exactly as `ParsingWorker` claims jobs, and is safe to run in multiple replicas.
- A delivery reaching a terminal outcome is never retried.
- `403` from Telegram marks the Candidate Unreachable permanently and terminates the delivery as `unreachable`. Blocking the bot is the Candidate's clearest possible opt-out and is honoured as one.
- `429` is not a failure. The worker waits the advertised `retry_after` and the delivery remains claimable.
- A Candidate who never initiated contact with the bot cannot be messaged; the delivery terminates as `unreachable` and is counted, not raised as an error.
- Transient errors retry with the existing jittered exponential backoff until the attempt ceiling, then terminate as `failed`.

## Dependencies
- Depends on: `02-alert-persistence-and-schema.md`, `05-telegram-bot-service.md`.
- Enables: `07-observability-and-verification.md`.

## Applicable skills
- `jobs`: claim, lease, attempt, backoff, and drain.
- `logging-best-practices`: per-delivery events and redaction.

## Implementation requirements
1. Reuse `retry_delay` and the drain-on-shutdown pattern from `workers.py` rather than reimplementing them.
2. Respect Telegram's throughput limits — roughly thirty messages per second across distinct recipients, and one per second within a single chat — as a transport concern, self-regulating rather than dropping work.
3. Compose each message as: the forwarded or quoted source post verbatim, a link back to the channel post, and one factual rationale line built from the stored match summary. The rationale must be assembled from canonical signal names, never free text.
4. Send bilingual English and Amharic copy, following the convention of the removed bot.
5. Skip deliveries for Candidates already marked Unreachable without attempting a send, and record the skip.
6. Mark the alert complete only when no non-terminal deliveries remain.
7. A crash between a successful Telegram send and the delivery-row commit must not re-send: prefer a claim-and-mark-attempted ordering that risks a missed message over one that risks a duplicate, and record the ambiguity.
8. The worker must be independently restartable and must not share a process lifecycle with the API request path.

## Configuration and compatibility
- Add send concurrency, per-second throughput bound, attempt ceiling, and backoff bounds.
- Reuse the existing worker lease and batch settings conventions.

## Observability and security
- Count deliveries by terminal outcome, count `429` occurrences and total backoff time, and gauge pending deliveries and oldest pending age.
- Histogram time from alert acceptance to last delivery, so fan-out latency at scale is visible.
- Never log message content, Telegram ID, or contact details. Log the delivery ID and candidate ID only.

## Verification
- Tests with a faked Telegram client covering `403`, `429` with `retry_after`, transient failure to attempt ceiling, and success.
- A test proving a mid-fan-out restart resumes without re-sending to already-delivered candidates.
- A test proving an Unreachable candidate is skipped without a send attempt on a subsequent alert.
- A test proving no product-level cap exists: a candidate qualifying for several alerts in one day receives all of them.

## Acceptance criteria
- Every Qualifying Candidate reachable by the bot receives the alert exactly once, and every one who does not is accounted for by a recorded terminal reason.
