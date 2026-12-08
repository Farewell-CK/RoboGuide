# ADR-0263 Conditional scoped experience and automatic distillation

- Status: Proposed
- Date: 2026-12-07

## Decision

A local executor can call EmbodiedMemoryStore.settle_delivery_workflow with its original invocation
and terminal result. A measured door refusal must match the attempt and route. The delivery profile
requires a four-second stop observation, displacement at most 0.01 m and speed at most 0.01 m/s.
The local store records a bounded factual summary, original mission, task and execution, scene and
world identity, conditions and original observation time. The local receipt also retains the original refusal and its digest. The workflow returns Failed.
Replay uses the immutable original binding. The ordinary Node provider owns publication.

The additive failure-episode/v0.2 contract retains these fields as planning evidence.
Verified v0.2 content selects grounding-context/v0.7 because v0.6 closes its content union.
Existing snapshots keep their existing serialization. Readers reject incorrect manifest provenance.
The configured provider list distinguishes an absent setting from an empty allowlist. Scope,
visibility and provider exclusions occur before body I/O. The configured scene and any declared world fingerprint must match after verification. An
unavailable configured topology excludes scoped content. Bounded gaps retain selector and reason; the full audit stays with the Request.
In-memory capture measurements count actual requests and monotonic elapsed time separately.

Manifest creation uses a publisher clock. Controller receipt time cannot order it against a
different host's observation. The explicit recovery observation therefore cites the exact prior
Artifact digest using the existing passage-state artifact_digest field. This causal reference,
matching passage, unconflicted Fresh open state and a load clearance reason can supersede a
conditional refusal. Geometric opening alone cannot clear a loaded-access refusal. Stale,
conflicting or unrelated observations leave the failure active. An approval recheck also rejects a withdrawn clearance, even if the door remains geometrically open. Local navigation retains its ordinary execution and safety checks.

The crate experience process gate records actual Node dispatch, original attempt status, automatic
publication, exact body readback, attribution and measured MuJoCo crate settlement. S4 runs with a
separate empty Controller/CAS so earlier receipts are preserved.
