# ADR-0261 Entity-scoped planning declarations

The optional MI service setting `[service] entity_planning_enabled = true` requires a
tenant-scoped mTLS Controller connection, a physical routing registry and tenant Node ownership.
Enable it for deployments representing their planning cohort in that registry. During Grounding,
GET /v1/planning/entities joins ownership, current routing and accepted registrations under
the Controller read lock. It returns the routing revision and per-entity canonical operations
and capability attributes. Unknown registration coverage is null. Registered capability attributes
are provider-declared planning data. Health, readiness, local owners, resource IDs and leases
stay in Control. Registry absence fails acquisition. An empty scoped view provides no witness.

GroundingContext v0.5 freezes this declaration within the original context digest and preserves
previous World, Memory and freshness semantics. Planner, Reviewer and Repairer see the same view.
An Actor needs at least one entity covering its operations and typed requirements across Tasks.
Explicit physical binding still requires an admitted fresh identity reference. A missing declaration
cannot justify a candidate. A proven incompatibility can enter bounded draft repair. An unknown
result requires new evidence. Matching supplies a necessary condition only. Control applies the
current authority and resource checks at admission and dispatch. Historical contexts keep their
original semantics, including during replay. The feature defaults off for existing deployments.

For an unbound Actor with only unknown registrations remaining, MI also checks the frozen
deployment planning profile across all of that Actor's Roles. If no published class covers
the required capability contracts and specified attribute values, MI reports the uncovered
draft for bounded repair. A compatible class, an unspecified class attribute or an absent
profile can leave the registration question open. Only a concrete registration can witness
exact operation support. Explicit bindings continue to use the named entity's declaration.
