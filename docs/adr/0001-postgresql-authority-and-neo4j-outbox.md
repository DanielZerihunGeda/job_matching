# ADR 0001: PostgreSQL authority and replayable Neo4j projection

Status: accepted

PostgreSQL is authoritative for retained validated documents, candidate identity
mappings, durable jobs and leases, attempts and status events, trusted extraction
artifacts, versioned parsed envelopes, normalized relational facts, and graph
outbox deliveries. Acceptance commits the document and job atomically. Parsing
commits relational rows and exactly one versioned outbox record atomically.

PostgreSQL and Neo4j cannot share an atomic transaction. Neo4j is therefore an
additive projection: a projector claims a PostgreSQL outbox lease, executes one
idempotent managed graph transaction, and acknowledges the outbox only after a
confirmed Neo4j commit. Ambiguous commits are retried against constrained keys
and the same snapshot/projection version. Neo4j can be rebuilt from PostgreSQL;
PostgreSQL cannot be rebuilt from Neo4j.

Telegram ID is a required identity anchor, never an authentication credential.
Authentication remains the replaceable service-caller dependency at the HTTP
boundary.
