# ADR-0271 Peer channel readiness timeout and failure reasons

- Status: Proposed
- Date: 2026-12-13

## Context

A direct peer channel can remain Planned while ready Tasks hold committed resources.
The [Catalog declaration](0269-capability-catalog-peer-channels.md) cannot establish readiness.

## Decision

Standalone Controllers accept `ROBOGUIDE_PEER_CHANNEL_READY_TIMEOUT_MS` as decimal
milliseconds from 1 through 86400000. Unset keeps the unbounded wait. Invalid values
and enabling the setting on a replica fail startup.

Runtime checkpoints the absolute deadline at channel registration. Restart and policy
changes preserve existing deadlines and leave untimed channels untimed. The inner
Integration checkpoint uses v24 while any channel retains a deadline. This prevents
an older writer from discarding a pending deadline. Snapshots without deadlines keep
v23. Restore rejects a mismatch between v24 and the presence of deadlines. All endpoints
must confirm the same instance with fresh evidence before the deadline. First readiness
retires the deadline. Subsequent loss follows the existing evidence expiry rules.

At or after expiry, the application timer fences the channel before dispatch. For the
current running Mission, Control fails ready Tasks requiring that channel and releases
the failed Group when attempts are terminal and release guards permit. The transaction
records `peer_channel_not_ready` on each affected `TaskExecutionFailed` (event v35)
and on `ExecutionGroupFailed`. Existing reasonless Task events retain their encoding.

## Consequences

A pair waiting for its first dispatch ends with zero allocations, Unknowns and attempts.
A timeout supplies no stop evidence and cannot clear an active or Unknown attempt.

`GET /v1/missions/{id}` optionally returns `failure_reason` on failed Missions and Tasks.
The Mission uses the current Group's committed failure. Each Task uses its own recorded
Controller or Node failure string in append order. Missing evidence leaves the field
absent. The handler captures the Mission view and failed Task identities together,
then releases the live Controller mutex before reading SQLite on a blocking worker.
Reads never copy a Group reason onto a Task or change execution state.
