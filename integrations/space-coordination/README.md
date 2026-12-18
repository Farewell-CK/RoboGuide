# Shared passage ordering (opt-in planning / adapter integration, #87)

This is an explicit integration, **not** a new Controller scheduler, a navigation
driver, or a default Mission rewrite. Existing ADR-0209 conflict checks on
registered Space volumes still decide admission and assignment. Physical motion,
safe stop and confirmation of actual clearance remain with the local robot.
No global map polling or high-frequency steering is added to the Controller.

## Contract

1. The deployment owns a fixed conflict domain, frame, anchor revision, and
   physical bottleneck. Size the margin for the full robot envelope, localization
   error and stopping distance. Register one capacity-one Space per participating
   node in the same conflict volume (use `Gate.footprint(height_mm)` with the
   existing topology registry). Bind each robot to its own operation/slot. This
   profile assumes exactly one eligible Space for the designated crossing on
   each robot. Reject ambiguous mappings before enabling it; never treat an
   arbitrary resource ID as authority.
2. Build an ordinary Mission plan with separate independent approach, crossing
   and subsequent navigation tasks. Each crossing directly depends on its own
   approach. A trusted map binding supplies both named destinations in integer
   millimetres. Waiting positions, exits and bypass routes must be reachable;
   endpoint checks do not certify the intervening paths. Use an independent
   session for each test; never rewrite a running Mission.
3. Before schema validation, review and admission, call `coordinate` once per
   competing cohort, e.g. outbound then return. It copies the draft, appends a
   Space demand only to crossings and chooses among unobstructed exits by
   priority then stable task ID. If B exits at A's waiting point, A must go
   first even if B arrives sooner. Colliding holds, colliding exits, trapped
   exits and cycles are rejected instead of silently reverting to slot-only
   motion. Replan externally on rejection. Standard plan validation, policy
   approval and live eligibility checks remain mandatory.
4. At the local adapter, for every peer on the same map, call `can_traverse`
   with the configured Space ID and the current invocation's `resource_ids`
   (not the slot-only allocation list). Call before and throughout crossing.
   Supply local fresh pose evidence from a trusted source; stale, missing,
   unauthenticated or uncertain peer observations must map to unknown.
   A false result is a veto, not a grant. Preserve independent local stopping.
   Report completion only after verifying actual clearance. A failed or
   Unknown transit is never evidence of physical clearance. Use ordinary
   reconciliation, not a timeout, to settle uncertain occupancy.

```python
from space_coordination import Gate, Passage, coordinate

gate = Gate("site", "map", "revision-1", (-500, -500), (500, 500), 350)
passes = (
    Passage("a-hold", "a-cross", (-2100, 0), (2100, -800)),
    Passage("b-hold", "b-cross", (2100, 800), (-2100, 0)),
)
# draft is the deployment's ordinary MissionPlan.to_json() result.
ordered_draft = coordinate(draft, gate, passes, separation_mm=1100, enabled=True)
```

Disabled by default: the original input is returned unchanged and no handler
or singleton is installed. This narrow profile does not discover peers, verify
an external localization feed, reserve moving trajectories, predict arrivals,
resolve arbitrary multi-Mission cycles, or handle reassignment or physical
release itself. It cannot replace collision avoidance or emergency stop.
Run `python -m unittest discover -s integrations/space-coordination` from repo root.
