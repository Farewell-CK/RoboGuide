# ADR-0070: Explicit Mission Actor Takeover After Confirmed Stop

- Status: Implemented in Control and the Controller HTTP application. Physical validation pending.
- Date: 2026-10-09

## Context

ADR-0007 and ADR-0040 deliberately forbid ordinary Role recovery from changing an existing
`ActorBinding`. Confirmed-stop recovery can safely repeat an intact operation on the same physical
owner, but it cannot make a different robot authoritative. The E2 fault study needs a separately
reported extension in which Dog-A is preferred and a registered Dog-B may take over only after the
current attempt is stopped and same-owner recovery is unavailable.

A second Node name is not a second robot. A takeover therefore needs deployment-owned entity
identity, exact routing topology, an executor-neutral operation, current capability/resource facts,
and an explicit operator authorization. It must not be inferred from model output or heartbeat loss.

## Decision

Control adds a one-shot `ActorTakeoverAuthorization` scoped to the exact Group, Task, Role and
logical Actor. It records the previous Node/entity, replacement Node/entity, exact physical registry
identity and revision, and a canonical SHA-256 evidence reference. Authorization performs no
Matching, reservation, Actor mutation or execution.

Authorization is rejected unless:

- the Group is Blocked and the exact role is unbound through the existing recovery transition;
- the role has an existing ActorBinding and the source entity routes through its current Node;
- source and replacement are distinct registered entities under one current registry revision;
- the Mission Actor is not immutably grounded to the source entity;
- no fixed single-Node placement remains installed, while any candidate restriction explicitly
  includes the standby Node;
- the standby is not already authoritative for another Actor in the Mission; and
- the supplied evidence reference is a canonical SHA-256 identity.

The authorization is carried through the existing
Match -> Schedule -> Proposal -> Commit -> Rebind pipeline. Matching contains only its exact standby
Node and still checks live eligibility, operation support and recovery declarations. Commit rechecks
the authorization and reserves resources through the existing authority. Rebind consumes the
durable commitment and atomically changes the role assignment and ActorBinding, then emits
`MissionActorTakenOver`. Failed validation leaves the Actor binding and Group unchanged.

The application retains the current-attempt physical-stop proof and repeat authorization.
Only original-owner Cancelled evidence can confirm the recovery stop.

## E2 deployment boundary

Official COHERENT `env4/task17` contains one dog. Dog-B testing is therefore an explicitly named
graph-level extension or a separate physical deployment and is never included in official benchmark
success-rate tables. The extension uses two independent entity registrations and executor-neutral
operation semantics. It must not alias Dog-B to Dog-A, copy world state, or rewrite an accepted
agent-specific operation inside the adapter.

## Compatibility

Ordinary recovery APIs and existing checkpoints remain valid; the new optional authorization field
defaults to absent. Existing role recovery still cannot cross Actor authority. Checkpoint restore
requires the exact registry revision named by a pending takeover commitment before Rebind.

## Application command

A recovery-admin for the Mission tenant may submit `POST /v1/executions/{execution_id}/takeover`
for its current attempt in a running Mission. Read the exact execution ID and Node from the
Mission's attempts. A running owner and its standby must declare the same accepted operation with
isolated execution stop and context-preserving repetition. Control checks the Actor's current
binding, grounding, placement, candidate restriction, and both routes in the same deployment
registry revision. A simultaneous active Role of the same Actor must settle first.
A held Mission cannot authorize a transfer.

For an active attempt the writer commits the Runtime stop and the chosen standby together.
For an already stopped, released Role the command reuses its original stop and may rebind
in the HTTP transaction. Use the original replacement ceiling. The earlier of the original
deadline and the requested timeout bounds the new intent. An identical pending request
retains that deadline. A conflicting, consumed, or expired authorization yields 409.
Malformed commands yield 400 and a viewer or operator receives 403.

After original-owner Cancelled and permitted release, Control issues the one-shot authorization
and matches only the requested entity. Temporary standby unavailability waits until the exclusive
deadline. A changed routing revision invalidates the intent. Commit, Rebind, ActorBinding and
`MissionActorTakenOver` are durable before the replacement Execute can leave the outbox.
GET `/v1/executions/{execution_id}/recovery` includes `actor_takeover`, null for ordinary
recovery. Its state is awaiting_stop, awaiting_standby, consumed, aborted, expired or invalidated.
Command receipts, Unknown, loss of contact and process exit cannot confirm stop.

### Example from the software test deployment

`POST /v1/executions/attempt-14:group-takeover-4:work-6:worker-1/takeover`

```json
{
  "schema_version": "roboguide.actor-takeover-command/v0.1",
  "expected_node_id": "node-a",
  "previous_entity_id": "entity-a",
  "replacement_entity_id": "entity-b",
  "evidence_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "repeat_authorized": true,
  "timeout_ms": 1000,
  "max_replacements": 2
}
```

`202 Accepted`

```json
{
  "status": "actor_takeover_accepted",
  "execution_id": "attempt-14:group-takeover-4:work-6:worker-1",
  "command_receipt_is_stop_proof": false,
  "stop_intent": {
    "execution_id": "attempt-14:group-takeover-4:work-6:worker-1",
    "requested_at_ms": 4,
    "deadline_ms": 1004,
    "timeout_ms": 1000,
    "max_replacements": 2,
    "confirmed_at_ms": null,
    "release_authorized": false,
    "aborted": false
  },
  "actor_takeover": {
    "execution_id": "attempt-14:group-takeover-4:work-6:worker-1",
    "target": {
      "group_id": "group-takeover",
      "task_ref": {
        "mission_id": "takeover-mission",
        "task_id": "work"
      },
      "role_id": "worker",
      "actor_id": "worker",
      "previous_node_id": "node-a",
      "previous_entity_id": "entity-a",
      "replacement_node_id": "node-b",
      "replacement_entity_id": "entity-b",
      "registry_id": "fleet",
      "registry_revision": 1,
      "evidence_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    },
    "requested_at_ms": 4,
    "deadline_ms": 1004,
    "state": "awaiting_stop",
    "consumed": false
  }
}
```

### Storage and acceptance

The existing application wrapper and EventLog codec are retained. The stop and standby are stored
in one Runtime checkpoint row under the original execution ID. Ordinary Role stops keep their
historical representation. A scoped row carries both required subobjects, `stop` and
`actor_takeover`. Older binaries cannot read that row as an ordinary stop. Upgrade eligible
Controller writers before the first use. On restart, supply the deployment's current physical
registry and reestablish Node sessions. Restoring the row never extends its deadline or supplies
stop proof.

The SQLite, HTTP and three-session tests in
`apps/integration-server/src/tests/fact_batch/actor_takeover.rs` exercise both orderings, restart,
negative authorizations and the downstream Actor binding. Hardware and E2 simulation acceptance
require independent runs.
