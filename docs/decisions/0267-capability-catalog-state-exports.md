# ADR-0267 Capability Catalog State exports

- Status: Proposed
- Date: 2026-12-13

## Context

A `shared_view` binding for pose or velocity needs a State export ID and payload schema.
Earlier catalogs did not declare these pairs. A deployment-independent declaration lets
planners select a contract without exposing live Node inventory or physical bindings.

## Decision

The opt-in `roboguide.capability-catalog/v0.4` requires exactly `schema_version`,
`capabilities`, `operations` and a `state_exports` array, which may be empty. Each entry
has exactly four nonblank strings — `state_export_id`, `field`, `payload_schema` and
`description`. Only `pose` and `velocity` are valid fields. The parser rejects duplicate
`(field, state_export_id)` pairs and sorts by `(field, state_export_id, payload_schema)`.

`to_json()` supplies the ordered declarations to the Planner, Reviewer and Repairer.
For v0.4, `validate_plan()` requires every non-`execution` binding in
`contexts[].shared_view.bindings` to match one declared triple exactly.
Catalogs v0.1, v0.2 and v0.3 retain their existing formats and validation. They reject
`state_exports` on input, omit it on output and skip the membership check.

## Consequences

`provider_mission_plan.py` constrains dependent fields in Structured Outputs. Both
`state_export_id` and `payload_schema` must be null for `execution` and nonblank for
`pose` or `velocity`. The schema also ties `reference` to relation kind and, outside compact
planner output, `verifier` to satisfaction basis. For rejected bindings, recovery hints in
`plan_validation.py` direct writers to copy both export values from a matching declaration
and leave missing contracts unresolved.

Catalog membership neither proves that a live Node exports the field nor grants access to
live inventory. The Controller retains runtime authority.
