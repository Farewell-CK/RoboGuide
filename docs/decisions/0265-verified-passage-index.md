# ADR-0265 Verified passage index and failure review

- Status: Proposed
- Date: 2026-12-12

## Context

The [bounded passage planner](0264-passage-planning-with-bounded-memory.md) can hold a
Request when unrelated records consume its verification budget. A failure manifest alone
cannot establish the scene, task conditions or passage. Reading every body on each trip
also consumes the lifetime of the World observations.

## Decision

The optional Mission reader index stores only routing fields from failure-episode/v0.2
after byte length, SHA-256, canonical encoding, schema and original source checks. Every
capture lists the live catalog and authorizes scope, visibility and provider before lookup.
Entries are keyed by authenticated tenant and complete metadata evidence ID. Changed
provenance, selector, size, digest or owner requires verification again. Selected
representatives always go through the current Artifact endpoint and original verifier.
Metadata-only failures never populate the index. A cache miss remains subject to the
normal acquisition and coverage limits.

Enable read-through indexing with `service.grounding_failure_index_enabled` and explicitly
admit the scoped failure schema. A dedicated reader may also supply a `PassageScope` with
a known operation, robot kind, trip load and endpoints. The reader intersects these with
the current topology and excludes only proven mismatches. The planner rejects reuse for
another scope. Shared service readers have no inferred trip scope.

Between requests, a host with the same authenticated context can call
`refresh_failure_index(max_bodies=32)` to verify missing entries in batches. Each call
rechecks the catalog. Check pending counts, stop on no progress and measure warm-up
separately. The service does not launch a background worker. Indexing uses a bounded
2,048-entry process-local cache. Restarts and eviction require new reads. Metadata processing
still scales with catalog size. No catalog, Artifact, Request or snapshot schema changes.

## Aggregation and review

Matching provider, scene, world, region, passage, operation, robot kind, failure category,
stop evidence, typed conditions and review phase share a representative. Every digest cited
by a current passage report remains separate, even if that report expires during acquisition.
The frozen diagnostics bind the representative, count and sorted membership checksum.
Capture metrics retain the member digests. Original receipts and catalog records are unchanged.
A clearance can supersede only the exact receipt it cites.

Operators can set `service.grounding_failure_deadlines` to an array of tables with
`digest`, `review_at_ms` and `expires_at_ms`. Each SHA-256 digest binds one policy.
Deadlines are absolute Mission clock values. Publisher clocks never set review age.
Before the first deadline a prior is active. The two inclusive cutoffs mark it as
needs_review and expired. Without a policy there is no automatic age cutoff. If the
shortest candidate depends on an unresolved review, the passage planner holds the Request.
The explicit Fresh clearance rules remain in effect. When approval freshness verification
is enabled, changed index policy, selected failures, group membership, incomplete coverage
or a review transition require a new draft. No deletion, motion or localization grant follows.

## Validation

See the [hospital supply scenario](../../scenarios/hospital-supply-loop-v0.1/README.md).
The process gate splits warm-up, retrieval and execution. The 1,000-entry test uses an
in-memory transport. The gate uses real loopback Node and Controller processes with
MuJoCo and mixed measured and synthetic history. Hardware validation remains separate.
