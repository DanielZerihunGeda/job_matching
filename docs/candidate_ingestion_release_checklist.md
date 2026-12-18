# Candidate ingestion release checklist

- [ ] Run PostgreSQL migrations with the migration role and archive the result.
- [ ] Verify API, worker, and projector least-privilege database grants.
- [ ] Provide service, PostgreSQL, LLM, and Neo4j credentials from the deployment secret manager.
- [ ] Use certificate-verified PostgreSQL and `neo4j+s://`/`bolt+s://` transport.
- [ ] Mount only the ClamAV Unix socket into the API container.
- [ ] Set bounded upload tmpfs, request, CPU, memory, page, character, and concurrency limits.
- [ ] Set and approve retention days, legal-hold handling, backup retention, and backup deletion.
- [ ] Test PostgreSQL backup/restore including retained bytes, snapshot tables, status history, and outbox.
- [ ] Size parsing workers and projectors against queue-age and outbox-lag targets.
- [ ] Verify ClamAV, LLM, PostgreSQL, and Neo4j timeout/retry budgets.
- [ ] Apply Neo4j schema and wait for every required index to report `ONLINE`.
- [ ] Run unit, contract, migration, recovery, concurrency, integration, redaction, and plan checks.
- [ ] Verify alert routing, with malware events routed to restricted security/audit telemetry.
- [ ] Roll back application images only; never roll back committed PostgreSQL migrations or retained state.
- [ ] Confirm no production document, credential, Telegram ID, or parsed PII is present in test data.

Capacity-dependent load targets and the concrete production retention/backup durations remain release-owner approvals.
