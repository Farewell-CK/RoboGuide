# ADR-0268 MissionPlan v0.12 observation bindings in Group shared views

Proposed on 2026-12-12.

## Context

Cooperating Tasks may need a reported observation such as zone occupancy. Execution
status, pose and velocity do not establish that observation. A plan needs to identify
the exact State record its participants intend to share.

## Decision

[MissionPlan v0.12](../../contracts/mission/v0.12/mission-plan.schema.json) adds
`observation` to Group shared view bindings and retains v0.11 scoped typed-map
semantics. Earlier plans reject this field. A plan explicitly admitted as v0.12
retains that version through serialization and recovery even without observations.

The binding names a ContextRole and requires a nonblank State export ID and payload
schema. Under capability catalog v0.4, Mission checks the entire triple of field,
export ID and schema against the declarations. The provider schema derives its
choices from the selected contract. An execution binding remains Runtime-backed.

## Consequences

The Controller uses the same bound Node, exact export and schema selection and State
freshness rules as for pose and velocity. It returns the record unchanged. A fresh
record may report an invalid observation. The consumer must interpret the payload
under the declared contract. No localization, physical clearance, action permission
or goal verification follows from the binding.

Deployments must supply their own State exports and select the v0.12 schema.
Local round-trip, HTTP, checkpoint and freshness tests cover software behavior.
Simulator and device acceptance require separate evidence.
