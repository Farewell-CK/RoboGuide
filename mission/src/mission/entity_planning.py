"""Frozen Controller declarations for checking co-located Actor requirements."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import cast

from mission.models import JSONObject, JSONValue, MissionPlan, MissionPlanError, RoleRequirement
from mission.planning_profile import DeploymentPlanningProfile
from mission.role import CapabilityConstraint, CapabilityContractRef, OperationRef

SCHEMA = "roboguide.entity-planning/v0.1"
RECOVERY_SCHEMA = "roboguide.entity-planning/v0.2"


class EntityPlanningUnavailable(RuntimeError):
    """Identify missing deployment evidence that model repair cannot supply."""


def _identity(ref: CapabilityContractRef | OperationRef) -> str:
    """Return the canonical operation or capability spelling used by registration."""
    return f"{ref.namespace}.{ref.name}@{ref.version}"


def _valid_identity(value: object) -> bool:
    """Accept only canonical versioned contract names."""
    if not isinstance(value, str):
        return False
    qualified, _, version = value.partition("@")
    namespace, _, name = qualified.rpartition(".")
    try:
        CapabilityContractRef.from_json(
            {"namespace": namespace, "name": name, "version": version}, "entity declaration"
        )
    except MissionPlanError:
        return False
    return True


def _valid_attributes(value: object) -> bool:
    """Check registered capability attributes before freezing them in provider input."""
    return isinstance(value, dict) and all(
        isinstance(key, str)
        and key.strip()
        and isinstance(item, (str, int, float))
        and (not isinstance(item, float) or math.isfinite(item))
        for key, item in value.items()
    )


def _validate_recovery(value: object, operations: list[str]) -> None:
    """Require exact registered operations and consistent Node stop and continuation facts."""
    if not isinstance(value, dict) or not value.keys() <= set(operations):
        raise ValueError("invalid execution recovery operations")
    for support in value.values():
        if not isinstance(support, dict) or set(support) != {"stop_scope", "continuation"}:
            raise ValueError("invalid execution recovery declaration")
        scope, continuation = support["stop_scope"], support["continuation"]
        if (
            scope not in ("execution", "execution-group", "unsupported")
            or continuation not in ("repeat-after-stop", "unsupported")
            or (scope == "unsupported" and continuation != "unsupported")
        ):
            raise ValueError("invalid execution recovery support")


@dataclass(frozen=True, slots=True)
class EntityPlanningEvidence:
    """Keep validated source content immutable through model calls and Request replay."""

    encoded: bytes

    @classmethod
    def from_json(cls, value: object) -> EntityPlanningEvidence:
        """Read the closed Controller projection, preserving unknown declarations."""
        if (
            not isinstance(value, dict)
            or set(value) != {"schema_version", "routing_revision", "entities"}
            or value["schema_version"] not in (SCHEMA, RECOVERY_SCHEMA)
        ):
            raise ValueError("invalid entity planning projection")
        entities = value["entities"]
        if (
            type(value["routing_revision"]) is not int
            or value["routing_revision"] < 0
            or not isinstance(entities, dict)
        ):
            raise ValueError("invalid entity planning revision or entities")
        fields = {"operations", "capabilities"}
        if value["schema_version"] == RECOVERY_SCHEMA:
            fields.add("execution_recovery")
        for entity, row in entities.items():
            if not isinstance(entity, str) or not entity.strip():
                raise ValueError("invalid planning entity identity")
            if row is None:
                continue
            if not isinstance(row, dict) or set(row) != fields:
                raise ValueError("invalid entity planning declaration")
            ops, caps = row["operations"], row["capabilities"]
            if (
                not isinstance(ops, list)
                or not ops
                or not all(_valid_identity(op) for op in ops)
                or len(ops) != len(set(ops))
            ):
                raise ValueError("invalid registered operations")
            if not isinstance(caps, dict) or not all(
                _valid_identity(k) and _valid_attributes(v) for k, v in caps.items()
            ):
                raise ValueError("invalid registered capabilities")
            if "execution_recovery" in row:
                _validate_recovery(row["execution_recovery"], ops)
        return cls(
            json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        )

    def to_json(self) -> JSONObject:
        """Restore an independent copy for a model or persistence consumer."""
        return cast(JSONObject, json.loads(self.encoded))

    def validate_plan(
        self, plan: MissionPlan, planning_profile: DeploymentPlanningProfile | None = None
    ) -> None:
        """Intersect per-role witnesses across tasks sharing one logical Actor."""
        from mission.plan_validation import PlanValidationError

        entities = cast(dict[str, JSONObject | None], self.to_json()["entities"])
        actors = {actor.actor_id: actor.physical_entity for actor in plan.mission.actors}
        contexts = {
            (ctx.context_id, r.role_id): r.actor_id for ctx in plan.contexts for r in ctx.roles
        }
        witnesses: dict[str, set[str]] = {}
        classes: dict[str, dict[str, JSONObject]] = {}
        if planning_profile is not None:
            classes = {
                cls.class_id: {
                    _identity(fact.contract): dict(fact.attributes) for fact in cls.capabilities
                }
                for cls in planning_profile.capability_classes
            }
        class_witnesses: dict[str, set[str]] = {}
        unknown_path = None
        for ti, task in enumerate(plan.tasks):
            for ri, role in enumerate(task.roles):
                actor = contexts.get((task.context_id, role.context_role or ""), role.actor_id)
                bound = actors.get(actor) if actor is not None else None
                candidates = {bound} if bound is not None else set(entities)
                if actor is not None:
                    candidates = witnesses.setdefault(actor, candidates)
                candidates.difference_update(
                    [
                        entity
                        for entity in candidates
                        if (row := entities.get(entity)) is not None and not _supports(row, role)
                    ]
                )
                path = f"/tasks/{ti}/roles/{ri}"
                if not candidates and entities:
                    raise PlanValidationError(
                        [
                            {
                                "code": "plan.entity_operation_incompatible",
                                "path": path,
                                "message": (
                                    f"{path}: no single declared entity covers the requirements "
                                    f"through {_identity(role.execution.operation)} "
                                    f"(actor={actor}, physical_entity={bound})."
                                ),
                            }
                        ]
                    )
                possible_classes = set(classes)
                if bound is None and classes:
                    if actor is not None:
                        possible_classes = class_witnesses.setdefault(actor, possible_classes)
                    possible_classes.intersection_update(
                        key
                        for key in classes
                        if _covers_requirements(classes[key], role, allow_unknown_attributes=True)
                    )
                if any(entities.get(entity) is not None for entity in candidates):
                    continue
                if (
                    bound is None
                    and entities
                    and planning_profile is not None
                    and not possible_classes
                ):
                    raise PlanValidationError(
                        [
                            {
                                "code": "plan.entity_profile_unsupported",
                                "path": path,
                                "message": (
                                    f"{path}: no registered declaration or published class covers "
                                    f"the accumulated requirements for Actor {actor}. "
                                    "Revise the draft using the declared capabilities. "
                                    "Spare entity support is unknown."
                                ),
                            }
                        ]
                    )
                if unknown_path is None:
                    unknown_path = path
        if unknown_path is not None:
            raise EntityPlanningUnavailable(f"{unknown_path}: entity operation support is unknown")


def _supports(row: JSONObject, role: RoleRequirement) -> bool:
    """Match operation and all typed requirements on the same declaration."""
    operations = cast(list[str], row["operations"])
    capabilities = cast(dict[str, JSONObject], row["capabilities"])
    if _identity(role.execution.operation) not in operations:
        return False
    return _covers_requirements(capabilities, role)


def _covers_requirements(
    capabilities: dict[str, JSONObject],
    role: RoleRequirement,
    *,
    allow_unknown_attributes: bool = False,
) -> bool:
    """Check the catalog-validated baseline contracts and attribute predicates together."""
    for requirement in role.capabilities:
        attributes = capabilities.get(_identity(requirement.contract))
        if attributes is None or not all(
            (allow_unknown_attributes and c.attribute not in attributes)
            or _matches(attributes.get(c.attribute), c)
            for c in requirement.constraints
        ):
            return False
    return True


def _matches(actual: JSONValue, constraint: CapabilityConstraint) -> bool:
    """Mirror Control's variant equality and floating point threshold comparison."""
    expected = constraint.value
    if constraint.operator == "equals":
        return type(actual) is type(expected) and actual == expected
    if type(actual) not in (int, float) or type(expected) not in (int, float):
        return False
    left, right = float(cast(float, actual)), float(expected)
    return left >= right if constraint.operator == "at-least" else left <= right
