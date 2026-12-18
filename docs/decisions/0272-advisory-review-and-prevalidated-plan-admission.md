# ADR-0272 Advisory semantic review and prevalidated MissionPlan admission

- Status: Proposed
- Date: 2026-12-18

## Context

In field operation, Mission Service (`mission/`) can produce a deterministically valid `MissionPlan`
draft (passing closed schema validation, physical entity grounding, authoritative executor
constraints, Capability Catalog checks, and Entity Planning validation) yet fail before reaching
operator approval or Controller admission because an external-LLM semantic Reviewer rejects the
draft over non-structural `task.delegate@v1` phrasing, oscillates across bounded repair attempts,
or suffers a transient provider outage.

Previously, deployments had only a binary switch (`mission.review_enabled = true | false`):

- With `review_enabled = true`, any non-approval Reviewer outcome (`RejectDraft`,
  `repair_budget_exhausted`, `repair_unavailable`, or a Reviewer/Repairer provider fault)
  terminated the Mission Request in `Failed`, stranding an otherwise valid immutable draft.
- With `review_enabled = false`, semantic review produced no evidence at all, and an empty
  `ApprovalPolicy` could auto-submit drafts without explicit operator sign-off.
- Operators with an already-verified canonical `MissionPlan` had no way to submit it through
  Mission Service without either re-running live external-LLM deliberation or bypassing Mission
  Service governance entirely via raw Controller `POST /v1/missions`.

## Decision

1. **Startup-frozen `mission.review_policy` (`blocking` | `advisory`)**:
   - `[mission]` accepts an optional `review_policy` defaulting to `"blocking"`, preserving 100%
     existing fail-closed behavior and historical provenance digests.
   - Setting `review_policy = "advisory"` requires `review_enabled = true` (invalid combinations
     fail startup) and is frozen into Mission Request provenance so mid-flight policy changes are
     fenced before `execute` or `approve`.
   - Under `advisory`, deterministic admission gates run unchanged and `RequestClarification` still
     routes to `NeedsClarification`. When semantic review ends without approval (`RejectDraft`,
     `repair_budget_exhausted`, `repair_unavailable`, Reviewer exception, or Repairer failure while
     the prior valid draft remains intact), Mission Service preserves the complete `review_history`,
     `rejected_drafts`, `issues`, and `failure_evidence` and escalates the immutable draft to
     mandatory explicit human approval (`AwaitingApproval`, or `AwaitingExecution` first for
     `draft_only` followed by `AwaitingApproval` after `execute`) with a stable `semantic-review:*`
     approval reason merged with `ApprovalPolicy`.
   - An advisory-escalated draft never auto-submits without explicit `approver`-role approval bound
     to its exact `(draft_revision, draft_digest)`, never bypasses passage safety, grounding
     freshness checks, Controller preflight, or Controller admission, and does not qualify for
     automatic LLM deployment recovery.

2. **Opt-in prevalidated `MissionPlan` admission (`roboguide.mission-request-create/v0.3`)**:
   - `[service]` accepts an optional Boolean `allow_prevalidated_plan_submission` defaulting to
     `false` (fail-closed) and frozen into provenance when enabled.
   - When enabled, `POST /v1/mission-requests` accepts `roboguide.mission-request-create/v0.3`
     (`schema_version`, `instruction`, `plan`, `submission_mode`, and optional `constraints`) under
     the existing `submitter` role, tenant authorization, HTTP audit, and `Idempotency-Key`
     contracts without invoking any external LLM (zero Interpreter, Planner, Reviewer, or Repairer
     calls).
   - Mission Service mints fresh unique `request_id` and `mission_id` identities, binds `mission.id`
     in a cloned plan copy, captures and validates a fresh `GroundingContextSnapshot`, and enforces
     every deterministic admission gate (`MissionPlan.from_json`, implementation support, physical
     entity grounding, authoritative executor constraints, Capability Catalog, Entity Planning,
     optional Controller `validate-plan`, and passage planning). Deterministic failures terminate in
     `Failed` with `RecoveryAction.REVIEW_INPUT` so `retry` never falls back into LLM deliberation.
   - Admitted prevalidated plans follow [explicit submission intent](0252-conversation-submission-intent.md)
     and `ApprovalPolicy`. When semantic review is configured on the service (`review_enabled = true`),
     a prevalidated plan additionally requires explicit `approver`-role approval
     (`prevalidated-plan:operator-approval-required`) so `submitter` callers cannot self-approve past
     deployment review policy.

3. **Delegation Reviewer calibration**:
   - `mission/prompts/v0/reviewer.md` clarifies that a grounded `task.delegate@v1` Task using
     `execution-report` with an admitted `task-profile` must not be hard-rejected solely because its
     local objective names physical outcomes, coordinates, or user-supplied local parameters when
     neither user intent nor `satisfaction_policy` requires `verifier-evidence`, and must not cycle
     `RepairPlan` over stylistic paraphrasing that preserves all grounded outcomes and restrictions.

## Consequences

- Deployments can eliminate external-LLM review as a single point of failure for Mission dispatch
  while keeping Proposal strictly separate from Commit, preserving full `review_history` and
  provenance auditability, and retaining every deterministic Mission Service and Control safety gate.
- Existing deployments using default `review_policy = "blocking"` and
  `allow_prevalidated_plan_submission = false` experience zero behavioral, schema, or provenance
  changes.
- No Rust Controller, Runtime, Node, or persisted `mission-request/v0.4` / `v0.5` schema changes are
  required.
