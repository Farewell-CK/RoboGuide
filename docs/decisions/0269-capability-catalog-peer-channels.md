# ADR-0269 Capability Catalog peer channels

- Status: Proposed
- Date: 2026-12-13

## Context

A `tightly-coupled-cooperation` Context requires a direct `peer_channel`. Earlier catalogs
did not declare which profile and message schema belong together. Planning needs this
vocabulary without consulting live Node observers.

## Decision

The opt-in `roboguide.capability-catalog/v0.5` requires exactly `schema_version`,
`capabilities`, `operations`, `state_exports` and `peer_channels`. The new array may be
empty. Each entry has exactly three nonblank strings — `profile_id`, `message_schema`
and `description`. The profile must match the MissionPlan identifier pattern
`^[a-z0-9][a-z0-9._-]*$`. Each profile selects one schema within a Catalog, so the
parser rejects repeated profile IDs even when the schemas differ. It preserves the
declared spelling and sorts by `(profile_id, message_schema)`.

`to_json()` supplies the ordered declarations to the Planner, Reviewer and Repairer.
For v0.5, `validate_plan()` retains the v0.4 State export checks and requires every
`contexts[].peer_channel` present in the plan to match a declared pair exactly.
Catalogs v0.1 through v0.4 reject `peer_channels` on input, omit it on output and
retain their existing plan validation and provider schemas.

## Consequences

The strict provider DTO limits tight cooperation to closed profile and message schema
pairs from the Catalog loaded at startup. An empty array removes that Context branch
and causes plan validation to reject any peer channel.

A declaration configures no transport and proves no endpoint readiness. The Controller
retains runtime authority and requires independent evidence from the participating peers.
