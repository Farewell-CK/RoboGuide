# ADR-0266 Memory V1 passage admission and service lifecycle

- Status: Proposed
- Date: 2026-12-12

## Context

The [verified passage index](0265-verified-passage-index.md) lets an interpreter or planner
see evidence, and the [deterministic selector](0264-passage-planning-with-bounded-memory.md)
uses it directly. A structurally valid generated draft could still select the refused gate
if semantic review agreed with the proposal. The same gap applied to repaired drafts.
A cold reader could exhaust the foreground verification budget before finding one local
refusal among unrelated records.

## Decision

A dedicated passage deployment binds one operation, one cart kind, a known or unknown load
and a pair of regions. Its plan represents one Task with one executing Role, whose route_id
names a single passage in an eligible topology route. The service validates that shape and
the original evidence after the last writer, with or without semantic review. It rechecks
the current evidence before submission, including delayed execution and independent approval.
Legal alternatives remain available. The guard never rewrites a draft or grants a motion.

An incomplete acquisition, undeclared crossing, current closure, conflicting reports, matching
active refusal or unresolved applicability holds the unsubmitted request. The Blocked record
has a stable issue code and no executable grant. Explicit retry obtains a new snapshot.
Prior submissions and existing deployment recovery keep their original reconciliation fences.
The deployment scope is part of deliberation identity. Generic unscoped deployments retain
their existing behavior.

The optional HTTP service worker verifies the live authorized catalog in bounded batches
under one configured tenant. It prewarms the process-local index and refreshes it periodically.
The service reports readiness separately from process health. Scoped requests wait for a
complete initial pass by returning a retryable hold. A failed refresh makes readiness
unavailable until verification succeeds. Closing the listener interrupts and joins its
worker before releasing the service lease. Each foreground capture still applies the current
catalog and provider admission, checks selected bytes and reevaluates physical freshness.
The index remains rebuildable. There is no new persistent index or inherited clock.

A deployment executor can attach a terminal observer to its existing workflow. An optional
Pilot adapter observer accepts only an attributable Failed native Task with one matching
structured failed leaf from a pinned tool provider and contract. A separate Connector
integration reads committed local terminal envelopes from a trusted directory. Both use the
[original receipt store](0263-conditional-scoped-experience-and-auto-distillation.md).
A memory failure cannot change the execution result or repeat dispatch. Native recovery
reads committed events only. No free-form response can establish physical stopping.

## Boundaries and verification

The Controller, Node, frozen evidence versions, local navigation and task authorization
contracts remain unchanged. This scope covers one named crossing per proposal. It does not
decide the safety of arbitrary multi-step routes. The local executor must supply a measured
refusal and the deployment must provide a reliable load and world binding.

The [operations guide](../development/memory-v1-operations.md) covers configuration,
failure handling and the independent offline, loopback RPC, HTTP restart and MuJoCo cases.
Verification of the software path does not establish field performance.
