# ADR-0270 Entity planning execution recovery

- Status: Proposed
- Date: 2026-12-13

## Context

Operation and capability declarations alone cannot show whether another entity can repeat
unfinished work after a controlled fault. Control already supports
[explicit Actor takeover after confirmed stop](0070-explicit-actor-takeover.md).

## Decision

With entity planning enabled, MI requests `GET /v1/planning/entities?version=v0.2`.
The tenant-scoped Controller read in [ADR-0261](0261-entity-planning-declarations.md)
returns `roboguide.entity-planning/v0.2`. Each known entity includes an `execution_recovery`
map keyed by canonical operation. Only the registered owner's declared `stop_scope` and
`continuation` appear. An empty map means no declarations. Unknown rows remain null.

Plain GET retains v0.1. Older Controllers ignore the query and return v0.1. MI accepts
both closed generations and freezes the returned declaration in the GroundingContext
digest. Request replay preserves the original generation without adding defaults.

## Consequences

For requested same-type replacement after a controlled fault, Planner, Reviewer and Repairer
can use one portable unbound Actor when at least two distinct capable entities declare
`execution` and `repeat-after-stop` for the same operation. Review rejects this recovery
claim with fewer than two witnesses, including v0.1. A conditional DAG branch is unnecessary.

The projection excludes Node identities, health, readiness, resources and leases. It grants
no stop, repeat or takeover authority. Control still requires explicit authorization, actual
stop evidence and current replacement eligibility.
