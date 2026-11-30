# ADR-0260: Role-scoped scheduling costs

Status: Proposed. Extends ADR-0205. Allocation (ADR-0206), original active gates
(ADR-0210), protected decision inputs (ADR-0244/0258) and timing (ADR-0259) retain
their existing contracts.

Registry v0.4 permits one enabled cost policy per tenant, candidate Node, optional
coarse Role capability and optional canonical operation. All declared axes must match.
Prefer operation plus capability, then operation only, then capability only, then global.
Read the operation from the accepted intent retained by normal or recovery matching.
Only Roles declaring a coarse capability match that axis; normalized Roles use their
exact operation. Neither a capability namespace nor a Node's other capabilities imply
a Role kind. The best matching source is selected before inspecting measurements:
unavailable, stale or conflicting evidence never borrows a less specific score.

Selections retain the union of their Roles' applicable winning source policies, including
unknown results and the original receive/decision clocks. The existing Mission cost view
retains all enabled assessments for its tenant. Candidate membership, expansion limits,
calendar timing, allocation and Unknown ownership are unchanged.

Absent scope fields are omitted. Registry v0.1 cannot carry costs; v0.2 and v0.3 cannot
carry scopes. An existing policy ID cannot change its tenant, Node or scope. Disable it in
a new revision and add a separate ID for the new interpretation. Registry upgrades are
monotonic and retain the original bytes and digest of each historical interpretation.

The Controller wrapper remains v60. No new execution or stop authority is introduced:
old writers refuse the closed v0.4 registry on restore, and pre-coordination wrappers
cannot carry v0.4 (even without watches). Upgrade and check the offline verifier and all
candidate Controller writers before enabling v0.4. An old offline verifier is not a
validator for a v0.4 deployment. After publication use a forward policy revision to
disable scoped costs; rolling back the writer binary does not downgrade the database.
