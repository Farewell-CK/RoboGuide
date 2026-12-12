# ADR-0264 Passage planning with bounded memory

- Status: Proposed
- Date: 2026-12-12

## Context

The deterministic crate planner previously used the eight failures shown in the briefing.
A ninth relevant failure could disappear from the decision. Foreign failures could also
consume all 32 slots before the reader verified their scene. Either case could send a loaded
carrier back to a door that had refused it.

## Decision

The passage planner uses the full verified snapshot and a caller-supplied operation, robot
kind and current load. A refusal code describes the earlier trip. A loaded-only condition
applies to a loaded carrier and does not apply to an empty carrier. If a required condition
remains unknown on the shortest otherwise eligible route, the planner holds the Request.
The planner restricts candidates to the requested endpoints and breaks distance ties by route ID.

Fresh closed, blocked or conflicting reports exclude a passage even without failure history.
The briefing and planner select the latest Fresh report using Controller receipt time less
the native sample age. [ADR-0263](0263-conditional-scoped-experience-and-auto-distillation.md)
still requires an exact Artifact reference. Only explicit clearance can lift a load restriction.
Each refusal retains its own identity. The reader rechecks physical age after Memory I/O.

For readers admitting scoped failures, the configured evidence count still bounds retention.
The reader may replace excluded candidates by inspecting up to 32 more candidates, capped at
one extra window. Replacement reads share the time remaining from one transport timeout
measured since verification began. Provider, scope and visibility checks precede body reads.
The catalog has no continuation signal. A full explicitly limited page or unread admitted
failure candidates produce a coverage gap for either failure version, including v0.1-only
readers. The reader preserves that gap even when exclusion diagnostics overflow.
A truncated or rejected input can hold the passage planner. This conservative policy can
reduce availability when many unrelated authorized records hide relevant evidence.

When no route is eligible, coverage is incomplete or a required condition is unknown, the
planner returns a typed issue. Mission records a Blocked Request with no draft or submission.
Explicit retry of this pre-draft hold captures new evidence. Existing approval and ambiguous
submission recovery rules remain in force. The deterministic crate planner adopts the policy.
Other planners must explicitly select it. No schema, execution permission, localization
claim or local navigation behavior changes.

The adapter checks original attempt bindings before capacity. When its immutable record budget
is full, settlement returns the executor's Failed terminal with memory_status set to
capacity_exhausted. It publishes no new prior and preserves existing receipts and conflicts.

## Verification

Run the [crate scenario](../../scenarios/crate-experience-loop-v0.1/README.md) and
mission/tests/test_passage_planning.py. Keep draft-only load controls, synthetic catalog
tests and the four MuJoCo execution outcomes separate. Hardware validation remains open.
