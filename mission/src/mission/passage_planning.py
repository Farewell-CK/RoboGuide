"""Select route candidates using verified evidence before rendering bounded briefings."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import cast

from mission.embodied_evidence import (
    FAILURE_EPISODE_SCHEMA,
    FAILURE_EPISODE_V2_SCHEMA,
    PASSAGE_CLEARANCE_REASONS,
    PASSAGE_STATE_SCHEMA,
    SceneRouteOption,
)
from mission.grounding_context import (
    GroundingContextSnapshot,
    GroundingFreshness,
    MemoryContentStatus,
    MemoryGroundingEvidence,
    StateGroundingEvidence,
    fresh_passage_statuses,
)
from mission.models import JSONObject, MissionPlan

PASSAGE_COVERAGE_GAPS = frozenset(
    {
        "memory_coverage_incomplete",
        "grounding_snapshot_truncated",
        "state_results_truncated",
        "state_unavailable",
        "memory_unavailable",
        "state_record_rejected",
        "memory_content_rejected",
        "memory_manifest_rejected",
    }
)


class PassagePlanningBlocked(Exception):
    """The current evidence cannot support a route draft for this task."""


class Applicability(StrEnum):
    """Relation between an observed prior and this trip's confirmed conditions."""

    MATCH = "match"
    MISMATCH = "mismatch"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class PassageTask:
    """Operation and carrier facts supplied by the caller for this traversal."""

    operation_contract: str
    robot_kind: str
    cargo_loaded: bool | None

    def matches(self, failure: JSONObject) -> Applicability:
        """Keep refusal codes as historical evidence and compare only actual task conditions."""
        if (
            failure["operation_contract"] != self.operation_contract
            or failure["robot_kind"] != self.robot_kind
        ):
            return Applicability.MISMATCH
        conditions = failure.get("applicable_conditions", {})
        if not isinstance(conditions, dict):
            return Applicability.UNKNOWN
        if "cargo_loaded" in conditions:
            required = conditions["cargo_loaded"]
            if type(required) is not bool or type(self.cargo_loaded) is not bool:
                return Applicability.UNKNOWN
            if required != self.cargo_loaded:
                return Applicability.MISMATCH
        if conditions.keys() - {"refusal_code", "cargo_loaded"}:
            return Applicability.UNKNOWN
        return Applicability.MATCH


@dataclass(frozen=True, slots=True)
class PassageScope:
    """Restrict a dedicated reader to one task profile and one pair of endpoints."""

    task: PassageTask
    origin: str
    destination: str

    @property
    def fingerprint(self) -> str:
        """Bind reusable snapshots to the same load, operation, robot and endpoints."""
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


def failure_phase(snapshot: GroundingContextSnapshot, memory: MemoryGroundingEvidence) -> str:
    """Recover the review disposition frozen with this verified representative."""
    for gap in snapshot.gaps:
        if gap.source == memory.evidence_id and gap.code in {
            "failure_expired",
            "failure_needs_review",
        }:
            return gap.code.removeprefix("failure_")
    return "active"


def passage_sample_order(item: StateGroundingEvidence) -> int:
    """Order a channel sample by Controller receipt discounted by its native age."""
    return item.received_at_ms - cast(int, cast(JSONObject, item.value)["sample_age_ms"])


def clears_failure(memory: MemoryGroundingEvidence, observation: JSONObject) -> bool:
    """Require a causal reference to this exact prior and clearance for restricted traffic."""
    artifact = memory.artifact
    failure = memory.content
    if not artifact or not failure or not artifact.get("content_digest"):
        return False
    if (
        observation.get("status") != "open"
        or observation.get("passage_id") != failure.get("passage_id")
        or observation.get("artifact_digest") != artifact["content_digest"]
    ):
        return False
    conditions = failure.get("applicable_conditions", {})
    if not isinstance(conditions, dict) or conditions.keys() - {"refusal_code", "cargo_loaded"}:
        return False
    if "cargo_loaded" in conditions and type(conditions["cargo_loaded"]) is not bool:
        return False
    category = failure["failure_category"]
    if category == "passage_blocked" and not failure.get("applicable_conditions"):
        return True
    return (
        category in {"access_refused", "payload_constraint", "passage_blocked"}
        and observation.get("reason") in PASSAGE_CLEARANCE_REASONS
    )


def _passage_impediments(
    snapshot: GroundingContextSnapshot, scope: PassageScope
) -> tuple[dict[str, str], dict[str, str]]:
    """Use the same frozen evidence to assess deterministic and proposed routes."""
    if "#passage-scope=" in snapshot.selection_policy_ref:
        expected = scope.fingerprint
        if not snapshot.selection_policy_ref.endswith("#passage-scope=" + expected):
            raise PassagePlanningBlocked("passage_scope_mismatch")
    topology = snapshot.scene_topology
    if topology is None:
        raise PassagePlanningBlocked("passage_topology_unavailable")
    if any(gap.code in PASSAGE_COVERAGE_GAPS for gap in snapshot.gaps):
        raise PassagePlanningBlocked("passage_evidence_incomplete")
    statuses = fresh_passage_statuses(snapshot.state_evidence)
    blocked = {
        pid: "closed_or_conflicting" for pid, values in statuses.items() if values != {"open"}
    }
    openings: dict[str, StateGroundingEvidence] = {}
    for state in snapshot.state_evidence:
        if (
            state.payload_schema == PASSAGE_STATE_SCHEMA
            and state.freshness is GroundingFreshness.FRESH
            and statuses.get(state.object_id) == {"open"}
        ):
            previous = openings.get(state.object_id)
            if previous is None or passage_sample_order(state) > passage_sample_order(previous):
                openings[state.object_id] = state
    uncertain: dict[str, str] = {}
    for memory in snapshot.memory_evidence:
        if (
            memory.content_status is not MemoryContentStatus.VERIFIED_CONTENT
            or memory.payload_schema not in {FAILURE_EPISODE_SCHEMA, FAILURE_EPISODE_V2_SCHEMA}
        ):
            continue
        failure = memory.content
        if not failure or failure.get("failure_category") not in {
            "access_refused",
            "payload_constraint",
            "passage_blocked",
            "clearance_insufficient",
        }:
            continue
        pid = failure.get("passage_id")
        if not isinstance(pid, str) or pid in blocked:
            continue
        match = scope.task.matches(failure)
        opening = openings.get(pid)
        if match is Applicability.MISMATCH or (
            opening is not None and clears_failure(memory, cast(JSONObject, opening.value))
        ):
            continue
        phase = failure_phase(snapshot, memory)
        if match is Applicability.UNKNOWN:
            uncertain[pid] = "passage_conditions_unknown"
        elif phase != "active":
            uncertain[pid] = "failure_" + phase
        else:
            blocked[pid] = "failure_active"
    return blocked, uncertain


def validate_passage_plan(
    snapshot: GroundingContextSnapshot, scope: PassageScope, plan: MissionPlan
) -> None:
    """Check one deployment-bound crossing without rewriting a valid alternative."""
    blocked, uncertain = _passage_impediments(snapshot, scope)
    if len(plan.tasks) != 1 or len(plan.tasks[0].roles) != 1:
        raise PassagePlanningBlocked("passage_task_shape_mismatch")
    execution = plan.tasks[0].roles[0].execution
    op = execution.operation
    if f"{op.namespace}.{op.name}@{op.version}" != scope.task.operation_contract:
        raise PassagePlanningBlocked("passage_operation_mismatch")
    parameters = dict(execution.parameters)
    pid = parameters.get("route_id")
    topology = snapshot.scene_topology
    if (
        not isinstance(pid, str)
        or topology is None
        or not any(
            route.from_region == scope.origin
            and route.to_region == scope.destination
            and route.via_passages == (pid,)
            for route in topology.routes
        )
    ):
        raise PassagePlanningBlocked("crossing_not_declared")
    if any(
        key in parameters and parameters[key] != expected
        for key, expected in (
            ("passage_id", pid),
            ("origin", scope.origin),
            ("destination", scope.destination),
            ("robot_kind", scope.task.robot_kind),
        )
    ):
        raise PassagePlanningBlocked("passage_binding_mismatch")
    if "cargo_loaded" in parameters and parameters["cargo_loaded"] is not scope.task.cargo_loaded:
        raise PassagePlanningBlocked("passage_load_mismatch")
    reason = blocked.get(pid) or uncertain.get(pid)
    if reason:
        raise PassagePlanningBlocked(reason)


def select_passage_route(
    snapshot: GroundingContextSnapshot,
    task: PassageTask,
    *,
    origin: str,
    destination: str,
) -> SceneRouteOption:
    """Choose the shortest eligible route for this endpoint pair, or hold without dispatch."""
    blocked, uncertain = _passage_impediments(snapshot, PassageScope(task, origin, destination))
    topology = snapshot.scene_topology
    assert topology is not None
    candidates = [
        route
        for route in topology.routes
        if route.from_region == origin
        and route.to_region == destination
        and blocked.keys().isdisjoint(route.via_passages)
    ]
    if not candidates:
        raise PassagePlanningBlocked("no_eligible_passage_route")
    best = min(candidates, key=lambda route: (route.distance_m, route.route_id))
    if not uncertain.keys().isdisjoint(best.via_passages):
        raise PassagePlanningBlocked("passage_conditions_unknown")
    return best


def indexed_failures_changed(
    original: GroundingContextSnapshot, current: GroundingContextSnapshot
) -> bool:
    """Guard delayed approval against a changed selection, group or local review decision."""
    if not any(
        tag in policy
        for tag in ("#failure-index=", "#review=")
        for policy in (original.selection_policy_ref, current.selection_policy_ref)
    ):
        return False
    if original.selection_policy_ref != current.selection_policy_ref or any(
        gap.code in PASSAGE_COVERAGE_GAPS for gap in current.gaps
    ):
        return True

    def identity(snapshot: GroundingContextSnapshot) -> tuple[object, ...]:
        """Compare stable identities without crossing observation clock domains."""
        return (
            snapshot.scene_topology,
            tuple(
                m.evidence_id
                for m in snapshot.memory_evidence
                if m.payload_schema in {FAILURE_EPISODE_SCHEMA, FAILURE_EPISODE_V2_SCHEMA}
            ),
            tuple(g for g in snapshot.gaps if g.code.startswith("failure_")),
        )

    return identity(original) != identity(current)
