"""Responses-compatible LLM adapters for Mission planning, review, and repair."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol, cast

from mission.capability_catalog import CanonicalCapabilityCatalog, CapabilityCatalogError
from mission.config import MissionSettings
from mission.contract_values import MissionPlanError
from mission.controller import MissionControllerError
from mission.deployment_assessment import InitialOperationAssessment
from mission.deployment_recovery import (
    DeploymentRecoveryAction,
    DeploymentRecoveryDecision,
    DeploymentRecoverySession,
    frozen_document,
)
from mission.entity_planning import EntityPlanningUnavailable
from mission.execution_planning_evidence import (
    ExecutionPlanningEvidence,
    ExecutionPlanningEvidenceError,
)
from mission.execution_profile import DeploymentExecutionProfile
from mission.grounding_context import (
    GroundingContextSnapshot,
    admitted_physical_entity_ids,
    dialogue_digest,
)
from mission.intent import GroundedIntent
from mission.memory_briefing import build_memory_briefing
from mission.models import JSONObject, JSONValue, MissionPlan
from mission.operation_effect_review import operation_effect_composition_review
from mission.plan_validation import PlanValidationError, draft_recovery_feedback, reference_issues
from mission.planning_profile import DeploymentPlanningProfile
from mission.planning_world_evidence import planning_world_review_payload
from mission.provenance import (
    capture_provider_http,
    ensure_provider_budget,
    provider_call,
    record_plan_assembly,
)
from mission.provider_errors import (
    MissionIdentityError,
)
from mission.provider_errors import (
    MissionProviderError as MissionProviderError,
)
from mission.provider_http import UrllibJsonTransport as UrllibJsonTransport
from mission.provider_http import transient_provider_error
from mission.provider_mission_plan import (
    ECHO_OBJECTIVE_PROFILE,
    HOST_OBJECTIVE_PROFILE,
    ProviderMissionPlanError,
    build_mission_plan_provider_schema,
    normalize_mission_plan_provider_output,
)
from mission.rejected_draft import DraftValidationUnavailable, RejectedPlanError
from mission.request_record import DialogueTurn, IntentAssessment
from mission.review import MissionPlanReview
from mission.satisfaction_policy import (
    MissionSatisfactionPolicy,
    authoritative_goal_predicate,
    validate_satisfaction_policy,
)
from mission.semantic_admission import validate_authoritative_executor_constraints
from mission.semantic_evidence import semantic_goal_review_payload
from mission.submission_evidence import canonical_plan_digest

# Backoffs precede two optional extra inference POSTs within the same caller budget.
_RETRY_DELAYS = (0.5, 1.5)


class JsonTransport(Protocol):
    """Send JSON requests behind an injectable network boundary."""

    def post_json(
        self,
        url: str,
        headers: Mapping[str, str],
        payload: JSONObject,
        timeout_seconds: float,
    ) -> JSONObject:
        """Post one JSON object and return one decoded JSON object."""
        ...


def _validate_planning_world(
    evidence: ExecutionPlanningEvidence | None, context: GroundingContextSnapshot
) -> None:
    """Fence source/snapshot mismatch before spending any Provider or regeneration call."""
    if evidence is not None:
        try:
            evidence.validate_world(context.semantic_evidence)
        except ExecutionPlanningEvidenceError as error:
            raise MissionProviderError(
                f"execution planning evidence is invalid: {error}", configuration_failure=True
            ) from error


def _validate_plan_output(
    value: JSONObject,
    mission_id: str,
    grounded_intent: GroundedIntent,
    capability_catalog: CanonicalCapabilityCatalog,
    satisfaction_policy: MissionSatisfactionPolicy | None,
    grounding_context: GroundingContextSnapshot,
    execution_profile: DeploymentExecutionProfile | None,
    execution_planning_evidence: ExecutionPlanningEvidence | None = None,
    planning_profile: DeploymentPlanningProfile | None = None,
) -> MissionPlan:
    """Validate one generated draft against identity, implementation, and Catalog boundaries."""
    plan = MissionPlan.from_json(value)
    if plan.mission.mission_id != mission_id:
        raise MissionProviderError("model changed the requested mission id")
    if plan.mission.objective != grounded_intent.objective:
        raise MissionProviderError("model changed the requested mission objective")
    if execution_profile is not None:
        plan = execution_profile.apply(plan)
    if execution_planning_evidence is not None:
        try:
            execution_planning_evidence.validate_world(grounding_context.semantic_evidence)
            execution_planning_evidence.validate_plan(plan)
        except ExecutionPlanningEvidenceError as error:
            raise MissionProviderError(str(error), configuration_failure=True) from error
    checks: tuple[tuple[str, Callable[[], None]], ...] = (
        ("plan.implementation_unsupported", plan.validate_implementation_support),
        (
            "plan.physical_grounding_invalid",
            lambda: plan.validate_physical_entity_grounding(
                admitted_physical_entity_ids(grounding_context)
            ),
        ),
        (
            "plan.executor_constraint_unfounded",
            lambda: validate_authoritative_executor_constraints(plan, grounding_context),
        ),
    )
    issues: list[JSONObject] = []
    for code, check in checks:
        try:
            check()
        except MissionPlanError as error:
            issues.append({"code": code, "path": "/", "message": str(error)})
    if issues:
        raise PlanValidationError(issues)
    try:
        capability_catalog.validate_plan(plan)
    except CapabilityCatalogError as error:
        raise PlanValidationError(
            [{"code": "plan.capability_catalog_invalid", "path": "/", "message": str(error)}]
        ) from error
    if grounding_context.entity_planning is not None:
        grounding_context.entity_planning.validate_plan(plan, planning_profile)
    validate_satisfaction_policy(plan, satisfaction_policy, grounding_context.semantic_evidence)
    return plan


def _validated_provider_draft(
    provider_output: JSONObject,
    canonical_schema: JSONObject,
    generated_at_ms: int,
    mission_id: str,
    grounded_intent: GroundedIntent,
    capability_catalog: CanonicalCapabilityCatalog,
    satisfaction_policy: MissionSatisfactionPolicy | None,
    grounding_context: GroundingContextSnapshot,
    execution_profile: DeploymentExecutionProfile | None,
    execution_planning_evidence: ExecutionPlanningEvidence | None = None,
    plan_validator: Callable[[MissionPlan], None] | None = None,
    provider_plan_profile: str = ECHO_OBJECTIVE_PROFILE,
    compact_planner_output: bool = False,
    planning_profile: DeploymentPlanningProfile | None = None,
) -> MissionPlan:
    """Normalize and admit a Planner or Repairer output with durable rejection payloads."""
    try:
        normalized = normalize_mission_plan_provider_output(
            provider_output,
            canonical_schema,
            profile=provider_plan_profile,
            objective=grounded_intent.objective,
            compact_planner_output=compact_planner_output,
        )
    except (MissionPlanError, ProviderMissionPlanError) as error:
        raise RejectedPlanError(
            str(error),
            stage="normalization",
            provider_output=provider_output,
            normalized_output=None,
            generated_at_ms=generated_at_ms,
        ) from error
    try:
        issues = reference_issues(normalized, grounding_context)
        if issues:
            raise PlanValidationError(issues)
        plan = _validate_plan_output(
            normalized,
            mission_id,
            grounded_intent,
            capability_catalog,
            satisfaction_policy,
            grounding_context,
            execution_profile,
            execution_planning_evidence,
            planning_profile,
        )
        if provider_plan_profile == HOST_OBJECTIVE_PROFILE:
            record_plan_assembly(provider_output, plan.to_json(), grounded_intent.to_json())
        if plan_validator is not None:
            try:
                plan_validator(plan)
            except MissionControllerError as error:
                raise DraftValidationUnavailable(
                    error,
                    provider_output=provider_output,
                    normalized_output=normalized,
                    generated_at_ms=generated_at_ms,
                ) from error
        return plan
    except EntityPlanningUnavailable as error:
        raise DraftValidationUnavailable(
            error,
            provider_output=provider_output,
            normalized_output=normalized,
            generated_at_ms=generated_at_ms,
        ) from error
    except MissionPlanError as error:
        raise RejectedPlanError(
            str(error),
            stage="plan_validation",
            provider_output=provider_output,
            normalized_output=normalized,
            generated_at_ms=generated_at_ms,
            validation_errors=(
                tuple({"stage": "plan_validation", **issue} for issue in error.validation_errors)
                if isinstance(error, PlanValidationError)
                else None
            ),
        ) from error
    except MissionProviderError as error:
        if error.configuration_failure:
            raise
        raise MissionIdentityError(
            str(error),
            provider_output=provider_output,
            normalized_output=normalized,
            generated_at_ms=generated_at_ms,
        ) from error


_STATIC_PLAN_PREFIX_KEYS: tuple[str, ...] = (
    "capability_catalog",
    "deployment_execution_profile",
    "deployment_planning_profile",
    "execution_planning_evidence",
    "satisfaction_policy",
)


def _split_static_prefix(
    payload: dict[str, JSONValue], static_keys: tuple[str, ...]
) -> tuple[str | None, str]:
    """Keep the stable prefix byte-for-byte and serialize the dynamic fields compactly."""
    static_payload: dict[str, JSONValue] = {
        key: payload.pop(key) for key in static_keys if key in payload
    }
    if not static_payload or not payload:
        merged = {**static_payload, **payload}
        return None, json.dumps(merged, ensure_ascii=False, sort_keys=True)
    return (
        json.dumps(static_payload, ensure_ascii=False, sort_keys=True)[:-1] + ", ",
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))[1:],
    )


def _round_coordinate(value: JSONValue) -> JSONValue:
    """Round finite numeric coordinates to millimetres and pass other values through unchanged."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return value
    return round(float(value), 3)


def _compact_reported_origin_content(content: JSONObject) -> JSONObject:
    """Summarize verified reported-origin content while preserving identity and pose semantics."""
    compact: dict[str, JSONValue] = {
        key: content[key]
        for key in (
            "schema_version",
            "memory_id",
            "node_id",
            "source_mission_id",
            "source_task_id",
            "localization_verified",
            "pose_measurement_time",
        )
        if key in content
    }
    if "motion_authorized" in content:
        compact["observation_grants_motion_authority"] = content["motion_authorized"]
    position = content.get("position")
    if isinstance(position, dict):
        compact["position"] = {
            key: _round_coordinate(position[key])
            if key in {"x_m", "y_m", "yaw_rad"}
            else position[key]
            for key in ("map_id", "map_revision", "x_m", "y_m", "yaw_rad", "frame_basis")
            if key in position
        }
    mapping_obs = content.get("mapping_observation")
    if isinstance(mapping_obs, dict):
        obs: dict[str, JSONValue] = {}
        if "availability" in mapping_obs:
            obs["availability"] = mapping_obs["availability"]
        val = mapping_obs.get("value")
        if isinstance(val, dict):
            for key in ("map_id", "mode", "has_map", "has_backup"):
                if key in val:
                    obs[key] = val[key]
        if obs:
            compact["mapping_observation"] = obs
    return compact


def _compact_scene_regions(regions: JSONValue) -> JSONValue:
    """Summarize scene region polygons by exact center and bounding box."""
    if not isinstance(regions, list):
        return regions
    compact: list[JSONValue] = []
    for region in regions:
        if not isinstance(region, dict):
            compact.append(region)
            continue
        entry: dict[str, JSONValue] = {
            key: region[key]
            for key in ("annotation_id", "name", "kind", "stale", "theta")
            if key in region
        }
        pts = region.get("points")
        if isinstance(pts, list) and pts:
            coords = [
                (float(p[0]), float(p[1]))
                for p in pts
                if isinstance(p, list)
                and len(p) >= 2
                and isinstance(p[0], int | float)
                and isinstance(p[1], int | float)
            ]
            if coords:
                xs = [p[0] for p in coords]
                ys = [p[1] for p in coords]
                entry["center_xy"] = [round(sum(xs) / len(xs), 3), round(sum(ys) / len(ys), 3)]
                entry["bounds_xy"] = [
                    round(min(xs), 3),
                    round(min(ys), 3),
                    round(max(xs), 3),
                    round(max(ys), 3),
                ]
        compact.append(entry)
    return compact


def project_grounding_for_llm(grounding_context: GroundingContextSnapshot) -> JSONObject:
    """Return a compact LLM view of grounding while leaving the audit snapshot untouched."""
    raw = grounding_context.to_json()
    state_list = raw.get("state_evidence")
    if isinstance(state_list, list):
        compact_state: list[JSONValue] = []
        for item in state_list:
            if not isinstance(item, dict):
                compact_state.append(item)
                continue
            schema = item.get("payload_schema")
            value = item.get("value")
            if not isinstance(value, dict):
                compact_state.append(item)
                continue
            projected_item: dict[str, JSONValue] = {
                key: item[key]
                for key in (
                    "evidence_id",
                    "object",
                    "freshness",
                    "payload_schema",
                    "semantic",
                    "source",
                )
                if key in item
            }
            if schema == "roboguide.world.robot-physical-observation/v0.1":
                compact_val: dict[str, JSONValue] = {
                    key: value[key]
                    for key in (
                        "physical_entity_id",
                        "damping_state",
                        "device_stop_verified",
                        "arrival_verified",
                        "remote_connection",
                        "shared_frame_verified",
                    )
                    if key in value
                }
                if "motion_authorized" in value:
                    compact_val["observation_grants_motion_authority"] = value["motion_authorized"]
                mapping = value.get("mapping")
                if isinstance(mapping, dict):
                    compact_mapping: dict[str, JSONValue] = {
                        k: mapping[k]
                        for k in (
                            "map_id",
                            "mode",
                            "map_revision_id",
                            "localization_verified",
                            "localization_quality",
                            "pose_measurement_time",
                            "response_availability",
                        )
                        if k in mapping
                    }
                    pose = mapping.get("reported_pose")
                    if isinstance(pose, dict):
                        compact_mapping["reported_pose"] = {
                            k: _round_coordinate(pose[k]) for k in ("x", "y", "theta") if k in pose
                        }
                    compact_val["mapping"] = compact_mapping
                posture = value.get("posture")
                if isinstance(posture, dict):
                    compact_val["posture"] = {
                        k: posture[k] for k in ("availability", "reported_posture") if k in posture
                    }
                battery = value.get("battery")
                if isinstance(battery, dict):
                    compact_val["battery"] = {
                        k: battery[k] for k in ("availability", "percent") if k in battery
                    }
                projected_item["value"] = compact_val
            elif schema == "roboguide.world.scene-targets/v0.2":
                compact_val = {
                    key: value[key]
                    for key in (
                        "physical_entity_id",
                        "availability",
                        "localization_verified",
                        "arrival_verified",
                        "reason",
                        "region_source_digest",
                        "source_node_id",
                    )
                    if key in value
                }
                def_json = value.get("definition_json")
                if isinstance(def_json, str):
                    try:
                        parsed = json.loads(def_json)
                    except json.JSONDecodeError:
                        compact_val["definition_json"] = def_json
                    else:
                        if isinstance(parsed, dict):
                            scene: dict[str, JSONValue] = {}
                            if "map_binding" in parsed:
                                scene["map_binding"] = parsed["map_binding"]
                            if "regions" in parsed:
                                scene["regions"] = _compact_scene_regions(parsed["regions"])
                            compact_val["scene"] = scene
                        elif isinstance(parsed, list):
                            compact_val["regions"] = _compact_scene_regions(parsed)
                        else:
                            compact_val["definition_json"] = def_json
                else:
                    compact_val["definition_json"] = def_json
                projected_item["value"] = compact_val
            else:
                projected_item = item
            compact_state.append(projected_item)
        raw["state_evidence"] = compact_state
    mem_list = raw.get("memory_evidence")
    if isinstance(mem_list, list):
        compact_mem: list[JSONValue] = []
        for mem in mem_list:
            if not isinstance(mem, dict):
                compact_mem.append(mem)
                continue
            projected_mem: dict[str, JSONValue] = {
                key: mem[key]
                for key in (
                    "evidence_id",
                    "selector",
                    "kind",
                    "provider_id",
                    "scope",
                    "visibility",
                    "payload_schema",
                    "media_type",
                    "content_status",
                    "owner",
                    "source_task_ref",
                )
                if key in mem
            }
            content = mem.get("content")
            if isinstance(content, dict):
                projected_mem["content"] = (
                    _compact_reported_origin_content(content)
                    if mem.get("payload_schema") == "roboguide.reported-origin/v0.1"
                    else content
                )
            artifact = mem.get("artifact")
            if isinstance(artifact, dict):
                if mem.get("content_status") == "MetadataOnly":
                    projected_mem["artifact"] = {
                        k: artifact[k] for k in ("byte_size", "media_type") if k in artifact
                    }
                else:
                    projected_mem["artifact"] = artifact
            compact_mem.append(projected_mem)
        raw["memory_evidence"] = compact_mem
    return raw


def _review_schema() -> JSONObject:
    """Return the strict provider schema for structured Mission review evidence."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["approved", "issues"],
        "properties": {
            "approved": {"type": "boolean"},
            "issues": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["code", "path", "message", "required_action"],
                    "properties": {
                        "code": {"type": "string"},
                        "path": {"type": "string"},
                        "message": {"type": "string"},
                        "required_action": {
                            "type": "string",
                            "enum": ["RepairPlan", "RequestClarification", "RejectDraft"],
                        },
                    },
                },
            },
        },
    }


def _with_semantic_goal(
    payload: JSONObject,
    grounding_context: GroundingContextSnapshot,
    policy: MissionSatisfactionPolicy | None,
) -> JSONObject:
    """Supply the frozen goal and exact policy predicate without changing ordinary inputs."""
    goal = semantic_goal_review_payload(grounding_context.semantic_evidence)
    if goal is None:
        return payload
    predicate = authoritative_goal_predicate(policy, grounding_context.semantic_evidence)
    if predicate is not None:
        goal["required_verifier_predicate"] = predicate
    return {**payload, "authoritative_semantic_goal": goal}


def _with_planning_world_evidence(
    payload: JSONObject, grounding_context: GroundingContextSnapshot
) -> JSONObject:
    """Expose fixed world facts while making unknowns and deployment boundaries explicit."""
    evidence = planning_world_review_payload(grounding_context.planning_world_evidence)
    if evidence is None:
        return payload
    return {**payload, "authoritative_planning_world_evidence": evidence}


def _with_operation_effect_review(
    payload: JSONObject,
    plan: MissionPlan,
    planning_profile: DeploymentPlanningProfile | None,
) -> JSONObject:
    """Attach an advisory effect comparison bound to this exact plan and profile."""
    if planning_profile is None:
        return payload
    return {
        **payload,
        "operation_effect_composition_review": operation_effect_composition_review(
            plan, planning_profile
        ),
    }


class _ResponsesClient:
    """Own shared provider transport and strict structured-output mechanics only."""

    def __init__(
        self,
        settings: MissionSettings,
        environment: Mapping[str, str],
        transport: JsonTransport | None = None,
    ) -> None:
        """Validate runtime provider access and retain injectable request dependencies."""
        if settings.llm.network_access != "enabled":
            raise MissionProviderError(
                "Mission LLM network access is disabled by configuration",
                configuration_failure=True,
            )
        self._settings = settings
        self._environment = environment
        self._transport = transport if transport is not None else UrllibJsonTransport()
        self._endpoint = settings.provider.endpoint(environment)
        self._api_key = settings.provider.api_key(environment)
        self._asset_digests = {
            path: hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            for path in (
                settings.schema_path,
                settings.prompts.interpreter_path,
                settings.prompts.planner_path,
                settings.prompts.reviewer_path,
                settings.prompts.repairer_path,
            )
        }
        if settings.provider_plan_profile == HOST_OBJECTIVE_PROFILE:
            path = settings.prompts.host_objective_path
            if path is None or not path.is_file():
                raise MissionProviderError(
                    "host-objective profile Prompt asset is missing", configuration_failure=True
                )
            self._asset_digests[path] = hashlib.sha256(path.read_bytes()).hexdigest()

    def _post_with_retries(
        self, headers: Mapping[str, str], payload: JSONObject, timeout: float
    ) -> JSONObject:
        """Share an exclusive monotonic deadline across attempts and record each actual POST."""
        delays = _RETRY_DELAYS[: self._settings.llm.max_http_retries]
        deadline = time.monotonic() + timeout
        last_error: MissionProviderError | None = None
        for attempt in range(len(delays) + 1):
            ensure_provider_budget()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if last_error is not None:
                    raise MissionProviderError(
                        f"{last_error} (deadline expired after {attempt} attempts)",
                        status_code=last_error.status_code,
                        transport_failure=last_error.transport_failure,
                    ) from last_error
                raise MissionProviderError(
                    "provider deadline expired before dispatch", transport_failure=True
                )
            started = int(time.time() * 1000)
            with capture_provider_http() as capture:
                try:
                    response = self._transport.post_json(
                        self._endpoint, headers, payload, remaining
                    )
                except Exception as error:
                    provider_call(
                        payload,
                        None,
                        error,
                        started,
                        int(time.time() * 1000),
                        http_timing=capture.timing,
                    )
                    if not isinstance(error, MissionProviderError) or not transient_provider_error(
                        error
                    ):
                        raise
                    last_error = error
                    if attempt == len(delays) or delays[attempt] >= deadline - time.monotonic():
                        raise MissionProviderError(
                            f"{error} (stopped after {attempt + 1} HTTP attempts)",
                            status_code=error.status_code,
                            transport_failure=error.transport_failure,
                        ) from error
                else:
                    provider_call(
                        payload,
                        response,
                        None,
                        started,
                        int(time.time() * 1000),
                        http_timing=capture.timing,
                    )
                    return response
            time.sleep(delays[attempt])
        raise AssertionError("bounded retry loop exhausted without a disposition")

    def _read_frozen_asset(self, path: Path) -> str:
        """Reject changed Prompt/schema bytes before a provider effect under the old identity."""
        raw = path.read_bytes()
        if (
            len(raw) > 2 * 1024 * 1024
            or self._asset_digests.get(path) != hashlib.sha256(raw).hexdigest()
        ):
            raise MissionProviderError(
                "Mission Prompt/schema changed since startup", configuration_failure=True
            )
        return raw.decode("utf-8")

    def _load_schema(self) -> JSONObject:
        """Load the configured JSON Schema used for strict provider output."""
        decoded: object = json.loads(self._read_frozen_asset(self._settings.schema_path))
        if not isinstance(decoded, dict) or not all(isinstance(key, str) for key in decoded):
            raise MissionProviderError(
                "Mission Plan schema must be a JSON object", configuration_failure=True
            )
        return cast(JSONObject, decoded)

    def _mission_plan_provider_schema(
        self,
        canonical_schema: JSONObject,
        mission_id: str,
        *,
        capability_catalog: CanonicalCapabilityCatalog | None = None,
        compact_planner_output: bool = False,
    ) -> JSONObject:
        """Bind the strict provider DTO to this request's exact Mission identity."""
        return build_mission_plan_provider_schema(
            canonical_schema,
            mission_id=mission_id,
            profile=self._settings.provider_plan_profile,
            bind_mission_id=not self._settings.llm.static_provider_schema,
            capability_catalog=capability_catalog,
            compact_planner_output=compact_planner_output,
        )

    def _plan_instructions(self, path: Path) -> str:
        """Select the frozen output profile before generation, never repair a returned goal."""
        prompt = self._load_prompt(path)
        if self._settings.provider_plan_profile == HOST_OBJECTIVE_PROFILE:
            profile_path = self._settings.prompts.host_objective_path
            if profile_path is None:
                raise MissionProviderError(
                    "host-objective Prompt is missing", configuration_failure=True
                )
            prompt += "\n\n" + self._load_prompt(profile_path)
        return prompt

    def _load_prompt(self, path: Path) -> str:
        """Load a nonblank, versioned prompt asset without interpolating mission data."""
        prompt = self._read_frozen_asset(path).strip()
        if not prompt:
            raise MissionProviderError(
                f"Mission prompt is empty: {path}", configuration_failure=True
            )
        return prompt

    def _satisfaction_policy_input(self) -> JSONObject | None:
        """Expose the startup-frozen system policy equally to planning, review, and repair."""
        policy = self._settings.satisfaction_policy
        return None if policy is None else policy.to_json()

    def _grounding_payload(self, grounding_context: GroundingContextSnapshot) -> JSONObject:
        """Select raw snapshot, compact grounding view, or bounded embodied briefing."""
        briefing_enabled = self._settings.llm.enable_memory_briefing
        projected = (
            project_grounding_for_llm(grounding_context)
            if briefing_enabled or self._settings.llm.compact_grounding_for_llm
            else grounding_context.to_json()
        )
        if briefing_enabled:
            projected["memory_briefing"] = build_memory_briefing(grounding_context).to_json()
            memories = projected.get("memory_evidence")
            if isinstance(memories, list):
                projected["memory_evidence"] = [
                    item
                    for item in memories
                    if isinstance(item, dict) and item.get("content_status") != "MetadataOnly"
                ]
        gaps = projected.get("gaps")
        if isinstance(gaps, list):
            projected["gaps"] = [
                gap
                for gap in gaps
                if isinstance(gap, dict)
                and gap.get("source") != "memory-isolation"
                and not (briefing_enabled and gap.get("code") == "memory_content_not_admitted")
            ]
        return projected

    def _request(
        self,
        *,
        model: str,
        instructions: str,
        input_text: str,
        schema_name: str,
        schema: JSONObject,
        service_tier: str | None = None,
        cacheable_prefix: str | None = None,
        cacheable_developer: bool = False,
        timeout_seconds: float | None = None,
        reasoning_effort: str | None = None,
    ) -> JSONObject:
        """Send one bounded Responses request, optionally placing an explicit cache breakpoint."""
        if not model.strip() or len(model) > 256:
            raise MissionProviderError(
                "requested model identity is invalid or too long", configuration_failure=True
            )
        headers = {"Content-Type": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload: JSONObject = {
            "model": model,
            "instructions": instructions,
            "input": input_text,
            "store": not self._settings.llm.disable_response_storage,
            "reasoning": {
                "effort": self._settings.llm.reasoning_effort
                if reasoning_effort is None
                else reasoning_effort
            },
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        if service_tier is not None:
            payload["service_tier"] = service_tier
        if cacheable_prefix is not None:
            payload.pop("instructions")
            payload["prompt_cache_options"] = {"mode": "explicit"}
            payload["input"] = [
                {
                    "role": "developer",
                    "content": [{"type": "input_text", "text": instructions}],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": cacheable_prefix,
                            "prompt_cache_breakpoint": {"mode": "explicit"},
                        },
                        {"type": "input_text", "text": input_text},
                    ],
                },
            ]
        elif cacheable_developer:
            payload.pop("instructions")
            payload["prompt_cache_options"] = {"mode": "explicit"}
            payload["input"] = [
                {
                    "role": "developer",
                    "content": [
                        {
                            "type": "input_text",
                            "text": instructions,
                            "prompt_cache_breakpoint": {"mode": "explicit"},
                        }
                    ],
                },
                {
                    "role": "user",
                    "content": [{"type": "input_text", "text": input_text}],
                },
            ]
        timeout = self._settings.llm.timeout_seconds
        response = self._post_with_retries(
            headers, payload, timeout if timeout_seconds is None else min(timeout, timeout_seconds)
        )
        if response.get("error") is not None:
            raise MissionProviderError(f"provider returned an error: {response['error']}")
        if response.get("status") != "completed":
            raise MissionProviderError(
                f"provider response was not completed: {response.get('status')}"
            )
        return response

    def _extract_output_json(self, response: JSONObject) -> JSONObject:
        """Extract the first output_text JSON object from a completed Responses payload."""
        output = response.get("output")
        if not isinstance(output, list):
            raise MissionProviderError("provider response has no output array")
        for item in output:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "output_text":
                    continue
                text = part.get("text")
                if not isinstance(text, str):
                    continue
                decoded: object = json.loads(text)
                if isinstance(decoded, dict) and all(isinstance(key, str) for key in decoded):
                    return cast(JSONObject, decoded)
                raise MissionProviderError("provider output_text must decode to a JSON object")
        raise MissionProviderError("provider response contains no output_text")


class ResponsesMissionPlanner:
    """Create MissionPlan drafts through a Responses-compatible provider."""

    def __init__(
        self,
        settings: MissionSettings,
        environment: Mapping[str, str],
        transport: JsonTransport | None = None,
        execution_profile: DeploymentExecutionProfile | None = None,
        planning_profile: DeploymentPlanningProfile | None = None,
        execution_planning_evidence: ExecutionPlanningEvidence | None = None,
        plan_validator: Callable[[MissionPlan], None] | None = None,
    ) -> None:
        """Create a Planner over transport mechanics that carry no Mission authority."""
        self._client = _ResponsesClient(settings, environment, transport)
        self._settings = settings
        self._execution_profile = execution_profile
        self._planning_profile = planning_profile
        self._execution_planning_evidence = execution_planning_evidence
        self._plan_validator = plan_validator

    def plan(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
    ) -> MissionPlan:
        """Generate a strict MissionPlan from the complete resolved Mission intent."""
        return self._plan_attempt(
            mission_id,
            grounded_intent,
            capability_catalog,
            grounding_context,
            feedback=None,
        )

    def regenerate(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
        previous_provider_output: JSONObject,
        validation_errors: list[JSONObject],
    ) -> MissionPlan:
        """Regenerate one draft from the frozen inputs plus structured rejection feedback.

        This is the bounded pre-validation recovery port: it receives the raw
        rejected provider output (never an invalid MissionPlan object) and
        re-runs the full normalization and validation chain. It stays
        distinct from the post-validation Reviewer/Repairer, whose inputs
        are always already-valid MissionPlans.
        """
        return self._plan_attempt(
            mission_id,
            grounded_intent,
            capability_catalog,
            grounding_context,
            feedback=draft_recovery_feedback(previous_provider_output, validation_errors),
        )

    def _plan_attempt(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
        feedback: JSONValue | None,
    ) -> MissionPlan:
        """Run one provider attempt, attaching raw outputs to structure failures.

        Provider transport/identity failures stay ``MissionProviderError``
        and never carry draft payloads; model-draft structure and Catalog
        violations become ``RejectedPlanError`` with the raw and normalized
        outputs for evidence and recovery.
        """
        _validate_planning_world(self._execution_planning_evidence, grounding_context)
        canonical_schema = self._client._load_schema()
        payload: dict[str, JSONValue] = {
            "mission_id": mission_id,
            "grounded_intent": grounded_intent.to_json(),
            "satisfaction_policy": self._client._satisfaction_policy_input(),
            "capability_catalog": capability_catalog.to_json(),
            "grounding_context": self._client._grounding_payload(grounding_context),
            **(
                {"deployment_execution_profile": self._execution_profile.to_json()}
                if self._execution_profile is not None
                else {}
            ),
            **(
                {"execution_planning_evidence": self._execution_planning_evidence.to_json()}
                if self._execution_planning_evidence is not None
                else {}
            ),
            **(
                {"deployment_planning_profile": self._planning_profile.to_json()}
                if self._planning_profile is not None
                else {}
            ),
        }
        if feedback is not None:
            payload["prevalidation_recovery_feedback"] = feedback
        plan_input = _with_planning_world_evidence(
            _with_semantic_goal(payload, grounding_context, self._settings.satisfaction_policy),
            grounding_context,
        )
        cacheable_prefix: str | None = None
        if self._settings.llm.planner_static_prefix_cache:
            cacheable_prefix, input_text = _split_static_prefix(
                dict(plan_input), _STATIC_PLAN_PREFIX_KEYS
            )
        else:
            input_text = json.dumps(plan_input, ensure_ascii=False, sort_keys=True)
        compact = self._settings.llm.planner_compact_output
        response = self._client._request(
            model=self._settings.llm.planner_model or self._settings.llm.model,
            instructions=self._client._plan_instructions(self._settings.prompts.planner_path),
            input_text=input_text,
            schema_name="mission_plan_compact_v1" if compact else "mission_plan_v0",
            schema=self._client._mission_plan_provider_schema(
                canonical_schema,
                mission_id,
                capability_catalog=capability_catalog,
                compact_planner_output=compact,
            ),
            service_tier=self._settings.llm.planner_service_tier,
            cacheable_prefix=cacheable_prefix,
            reasoning_effort=self._settings.llm.planner_reasoning_effort,
        )
        generated_at_ms = int(time.time() * 1000)
        provider_output = self._client._extract_output_json(response)
        return _validated_provider_draft(
            provider_output,
            canonical_schema,
            generated_at_ms,
            mission_id,
            grounded_intent,
            capability_catalog,
            self._settings.satisfaction_policy,
            grounding_context,
            self._execution_profile,
            self._execution_planning_evidence,
            self._plan_validator,
            self._settings.provider_plan_profile,
            compact_planner_output=compact,
            planning_profile=self._planning_profile,
        )


class ResponsesMissionReviewer:
    """Review validated MissionPlan drafts without modifying them."""

    def __init__(
        self,
        settings: MissionSettings,
        environment: Mapping[str, str],
        transport: JsonTransport | None = None,
        execution_profile: DeploymentExecutionProfile | None = None,
        planning_profile: DeploymentPlanningProfile | None = None,
        execution_planning_evidence: ExecutionPlanningEvidence | None = None,
    ) -> None:
        """Create a Reviewer adapter over the shared Responses request implementation."""
        self._client = _ResponsesClient(settings, environment, transport)
        self._settings = settings
        self._execution_profile = execution_profile
        self._planning_profile = planning_profile
        self._execution_planning_evidence = execution_planning_evidence

    def review(
        self,
        grounded_intent: GroundedIntent,
        plan: MissionPlan,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
        *,
        original_dialogue: tuple[DialogueTurn, ...] = (),
    ) -> MissionPlanReview:
        """Review the plan against its exact grounded input and authority boundaries."""
        return self.review_runtime(
            grounded_intent,
            plan,
            capability_catalog,
            grounding_context,
            None,
            original_dialogue=original_dialogue,
        )

    def review_runtime(
        self,
        grounded_intent: GroundedIntent,
        plan: MissionPlan,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
        runtime_context: JSONObject | None,
        *,
        original_dialogue: tuple[DialogueTurn, ...] = (),
    ) -> MissionPlanReview:
        """Review runtime advice while retaining separate administrative permission."""
        validate_satisfaction_policy(
            plan, self._settings.satisfaction_policy, grounding_context.semantic_evidence
        )
        if self._execution_planning_evidence is not None:
            try:
                self._execution_planning_evidence.validate_world(
                    grounding_context.semantic_evidence
                )
                self._execution_planning_evidence.validate_plan(plan)
            except ExecutionPlanningEvidenceError as error:
                raise MissionProviderError(
                    f"execution planning evidence is invalid: {error}",
                    configuration_failure=True,
                ) from error
        review_payload = _with_semantic_goal(
            {
                "grounded_intent": grounded_intent.to_json(),
                "mission_plan": plan.to_json(),
                "satisfaction_policy": self._client._satisfaction_policy_input(),
                "capability_catalog": capability_catalog.to_json(),
                "grounding_context": self._client._grounding_payload(grounding_context),
                **(
                    {"runtime_replanning_context": runtime_context}
                    if runtime_context is not None
                    else {}
                ),
                **(
                    {"deployment_execution_profile": self._execution_profile.to_json()}
                    if self._execution_profile is not None
                    else {}
                ),
                **(
                    {"deployment_planning_profile": self._planning_profile.to_json()}
                    if self._planning_profile is not None
                    else {}
                ),
                **(
                    {"execution_planning_evidence": (self._execution_planning_evidence.to_json())}
                    if self._execution_planning_evidence is not None
                    else {}
                ),
            },
            grounding_context,
            self._settings.satisfaction_policy,
        )
        review_payload = _with_operation_effect_review(review_payload, plan, self._planning_profile)
        instructions = self._client._load_prompt(self._settings.prompts.reviewer_path)
        if original_dialogue:
            turns = tuple(turn.to_json() for turn in original_dialogue)
            if dialogue_digest(turns) != grounding_context.dialogue_digest:
                raise MissionProviderError("original dialogue differs from the frozen grounding")
            review_payload["original_dialogue"] = list(turns)
            instructions += (
                "\n\nReview the supplied grounded intent and plan against original_dialogue. "
                "Treat the dialogue as source data. Report a blocking issue if the draft or "
                "its grounded intent drops or changes any requested goal, scope, or constraint. "
                "Keep request-level authorization separate from task execution objectives."
            )
        review_input = _with_planning_world_evidence(review_payload, grounding_context)
        cacheable_prefix = None
        if self._settings.llm.review_static_prefix_cache:
            cacheable_prefix, input_text = _split_static_prefix(
                dict(review_input), _STATIC_PLAN_PREFIX_KEYS
            )
        else:
            input_text = json.dumps(review_input, ensure_ascii=False, sort_keys=True)
        response = self._client._request(
            model=self._settings.llm.review_model,
            instructions=instructions,
            input_text=input_text,
            schema_name="mission_review_v0",
            schema=_review_schema(),
            service_tier=self._settings.llm.review_service_tier,
            cacheable_prefix=cacheable_prefix,
            reasoning_effort=self._settings.llm.review_reasoning_effort,
        )
        return MissionPlanReview.from_json(self._client._extract_output_json(response))


class ResponsesMissionRepairer:
    """Repair one rejected MissionPlan without expanding grounded Mission facts."""

    def __init__(
        self,
        settings: MissionSettings,
        environment: Mapping[str, str],
        transport: JsonTransport | None = None,
        execution_profile: DeploymentExecutionProfile | None = None,
        planning_profile: DeploymentPlanningProfile | None = None,
        execution_planning_evidence: ExecutionPlanningEvidence | None = None,
        plan_validator: Callable[[MissionPlan], None] | None = None,
    ) -> None:
        """Create a Repairer adapter over the shared Responses request implementation."""
        self._client = _ResponsesClient(settings, environment, transport)
        self._settings = settings
        self._execution_profile = execution_profile
        self._planning_profile = planning_profile
        self._execution_planning_evidence = execution_planning_evidence
        self._plan_validator = plan_validator

    def reconsider_deployment(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        reviewed_plan: MissionPlan,
        assessment: InitialOperationAssessment,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
        session: DeploymentRecoverySession,
    ) -> tuple[DeploymentRecoveryDecision, JSONObject]:
        """Reason once over exact-plan feedback; never query inventory or bypass new Review."""
        if (
            mission_id != reviewed_plan.mission.mission_id
            or not assessment.matches_plan(reviewed_plan)
            or (
                session.request_id != grounding_context.request_id
                or session.mission_id != mission_id
                or not session.attempts
                or session.attempts[-1].outcome != "pending"
                or session.attempts[-1].assessment != assessment
                or session.attempts[-1].input_plan_digest
                != canonical_plan_digest(reviewed_plan.to_json())
                or session.attempts[-1].grounding_context_digest != grounding_context.context_digest
            )
        ):
            raise MissionProviderError(
                "deployment recovery inputs are detached", configuration_failure=True
            )
        _validate_planning_world(self._execution_planning_evidence, grounding_context)
        canonical_schema = self._client._load_schema()
        plan_schema = self._client._mission_plan_provider_schema(
            canonical_schema, mission_id, capability_catalog=capability_catalog
        )
        definitions = plan_schema.pop("$defs")
        schema: JSONObject = {
            "type": "object",
            "additionalProperties": False,
            "required": ["action", "explanation", "replacement_plan"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [item.value for item in DeploymentRecoveryAction],
                },
                "explanation": {"type": "string"},
                "replacement_plan": {"anyOf": [plan_schema, {"type": "null"}]},
            },
            "$defs": definitions,
        }
        payload: JSONObject = {
            "request_mode": "deployment_recovery",
            "mission_id": mission_id,
            "grounded_intent": grounded_intent.to_json(),
            "reviewed_plan": reviewed_plan.to_json(),
            "initial_operation_assessment": assessment.to_json(),
            "capability_catalog": capability_catalog.to_json(),
            "grounding_context": self._client._grounding_payload(grounding_context),
            "satisfaction_policy": self._client._satisfaction_policy_input(),
            "recovery_budget": {
                "max_attempts": session.max_attempts,
                "attempt_index": len(session.attempts),
                "expires_at_ms": session.expires_at_ms,
            },
            "prior_attempts": [
                {
                    "input_plan_digest": item.input_plan_digest,
                    "assessment": item.assessment.to_json(),
                    "decision": item.decision.to_json() if item.decision else None,
                    "outcome": item.outcome,
                }
                for item in session.attempts[:-1]
            ],
            **(
                {"deployment_execution_profile": self._execution_profile.to_json()}
                if self._execution_profile
                else {}
            ),
            **(
                {"deployment_planning_profile": self._planning_profile.to_json()}
                if self._planning_profile
                else {}
            ),
            **(
                {"execution_planning_evidence": self._execution_planning_evidence.to_json()}
                if self._execution_planning_evidence is not None
                else {}
            ),
        }
        if self._planning_profile is not None:
            payload["operation_effect_composition_review"] = operation_effect_composition_review(
                reviewed_plan, self._planning_profile
            )
        remaining_seconds = (session.expires_at_ms - int(time.time() * 1000)) / 1000
        if remaining_seconds <= 0:
            raise TimeoutError("deployment recovery deadline expired before Provider call")
        reconsider_input = _with_planning_world_evidence(
            _with_semantic_goal(payload, grounding_context, self._settings.satisfaction_policy),
            grounding_context,
        )
        reconsider_prefix: str | None = None
        if self._settings.llm.repair_static_prefix_cache:
            reconsider_prefix, reconsider_text = _split_static_prefix(
                dict(reconsider_input), _STATIC_PLAN_PREFIX_KEYS
            )
        else:
            reconsider_text = json.dumps(reconsider_input, ensure_ascii=False, sort_keys=True)
        response = self._client._request(
            model=self._settings.llm.repair_model or self._settings.llm.model,
            instructions=self._client._plan_instructions(self._settings.prompts.repairer_path),
            input_text=reconsider_text,
            schema_name="deployment_recovery_v0",
            schema=schema,
            service_tier=self._settings.llm.repair_service_tier,
            cacheable_prefix=reconsider_prefix,
            timeout_seconds=remaining_seconds,
            reasoning_effort=self._settings.llm.repair_reasoning_effort,
        )
        try:
            raw = self._client._extract_output_json(response)
        except (ValueError, TypeError) as error:
            raise MissionProviderError("deployment recovery output is not a JSON object") from error
        try:
            frozen_document(raw)
            if set(raw) != {"action", "explanation", "replacement_plan"}:
                raise ValueError("deployment recovery decision fields are invalid")
            action_value = raw["action"]
            if not isinstance(action_value, str):
                raise ValueError("deployment recovery action must be text")
            action = DeploymentRecoveryAction(action_value)
            replacement = raw["replacement_plan"]
            plan = None
            if replacement is not None:
                if action is not DeploymentRecoveryAction.REVISE or not isinstance(
                    replacement, dict
                ):
                    raise ValueError("only revise_plan may return a replacement plan")
                plan = _validated_provider_draft(
                    replacement,
                    canonical_schema,
                    int(time.time() * 1000),
                    mission_id,
                    grounded_intent,
                    capability_catalog,
                    self._settings.satisfaction_policy,
                    grounding_context,
                    self._execution_profile,
                    self._execution_planning_evidence,
                    self._plan_validator,
                    self._settings.provider_plan_profile,
                    planning_profile=self._planning_profile,
                )
            explanation = raw["explanation"]
            if not isinstance(explanation, str):
                raise ValueError("deployment recovery explanation must be text")
            decision = DeploymentRecoveryDecision(action, explanation, plan)
            return decision, raw
        except Exception as error:
            if isinstance(error, ValueError) and not isinstance(error, RejectedPlanError):
                failure = MissionProviderError("deployment recovery decision is malformed")
                try:
                    frozen_document(raw)
                except (TypeError, ValueError):
                    pass
                else:
                    failure.recovery_provider_output = raw  # type: ignore[attr-defined]
                raise failure from error
            error.recovery_provider_output = raw  # type: ignore[attr-defined]
            raise

    def replan(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        original_plan: MissionPlan,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
        runtime_context: JSONObject,
    ) -> MissionPlan:
        """Generate a runtime candidate from actual evidence without inventing Review."""
        return self._repair_attempt(
            mission_id,
            grounded_intent,
            original_plan,
            None,
            capability_catalog,
            grounding_context,
            feedback=None,
            runtime_context=runtime_context,
        )

    def repair(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        rejected_plan: MissionPlan,
        review: MissionPlanReview,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
    ) -> MissionPlan:
        """Generate and validate one complete replacement draft from structured findings."""
        return self._repair_attempt(
            mission_id,
            grounded_intent,
            rejected_plan,
            review,
            capability_catalog,
            grounding_context,
            feedback=None,
        )

    def regenerate(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        rejected_plan: MissionPlan,
        review: MissionPlanReview,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
        previous_provider_output: JSONObject,
        validation_errors: list[JSONObject],
    ) -> MissionPlan:
        """Retry an invalid repair against the same draft, review, and frozen context."""
        return self._repair_attempt(
            mission_id,
            grounded_intent,
            rejected_plan,
            review,
            capability_catalog,
            grounding_context,
            feedback=draft_recovery_feedback(previous_provider_output, validation_errors),
        )

    def _repair_attempt(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        rejected_plan: MissionPlan,
        review: MissionPlanReview | None,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot,
        feedback: JSONObject | None,
        runtime_context: JSONObject | None = None,
    ) -> MissionPlan:
        """Call Repairer once and preserve raw output on model-draft validation failure."""
        _validate_planning_world(self._execution_planning_evidence, grounding_context)
        canonical_schema = self._client._load_schema()
        payload: JSONObject = {
            "mission_id": mission_id,
            "grounded_intent": grounded_intent.to_json(),
            "rejected_plan": rejected_plan.to_json(),
            "satisfaction_policy": self._client._satisfaction_policy_input(),
            "review": review.to_json() if review is not None else None,
            "capability_catalog": capability_catalog.to_json(),
            "grounding_context": self._client._grounding_payload(grounding_context),
            **(
                {"deployment_execution_profile": self._execution_profile.to_json()}
                if self._execution_profile is not None
                else {}
            ),
            **(
                {"deployment_planning_profile": self._planning_profile.to_json()}
                if self._planning_profile is not None
                else {}
            ),
            **(
                {"execution_planning_evidence": self._execution_planning_evidence.to_json()}
                if self._execution_planning_evidence is not None
                else {}
            ),
        }
        if feedback is not None:
            payload["repair_prevalidation_recovery_feedback"] = feedback
        if runtime_context is not None:
            payload["runtime_replanning_context"] = runtime_context
        repair_payload = _with_semantic_goal(
            payload,
            grounding_context,
            self._settings.satisfaction_policy,
        )
        repair_payload = _with_operation_effect_review(
            repair_payload, rejected_plan, self._planning_profile
        )
        repair_input = _with_planning_world_evidence(repair_payload, grounding_context)
        repair_prefix: str | None = None
        if self._settings.llm.repair_static_prefix_cache:
            repair_prefix, repair_text = _split_static_prefix(
                dict(repair_input), _STATIC_PLAN_PREFIX_KEYS
            )
        else:
            repair_text = json.dumps(repair_input, ensure_ascii=False, sort_keys=True)
        response = self._client._request(
            model=self._settings.llm.repair_model or self._settings.llm.model,
            instructions=self._client._plan_instructions(self._settings.prompts.repairer_path),
            input_text=repair_text,
            schema_name="mission_plan_repair_v0",
            schema=self._client._mission_plan_provider_schema(
                canonical_schema, mission_id, capability_catalog=capability_catalog
            ),
            service_tier=self._settings.llm.repair_service_tier,
            cacheable_prefix=repair_prefix,
            reasoning_effort=self._settings.llm.repair_reasoning_effort,
        )
        generated_at_ms = int(time.time() * 1000)
        return _validated_provider_draft(
            self._client._extract_output_json(response),
            canonical_schema,
            generated_at_ms,
            mission_id,
            grounded_intent,
            capability_catalog,
            self._settings.satisfaction_policy,
            grounding_context,
            self._execution_profile,
            self._execution_planning_evidence,
            self._plan_validator,
            self._settings.provider_plan_profile,
            planning_profile=self._planning_profile,
        )


class ResponsesMissionInterpreter:
    """Ground text instructions through the same bounded Responses provider boundary."""

    def __init__(
        self,
        settings: MissionSettings,
        environment: Mapping[str, str],
        transport: JsonTransport | None = None,
    ) -> None:
        """Create a provider adapter while reusing strict request and response handling."""
        self._client = _ResponsesClient(settings, environment, transport)
        self._settings = settings

    def interpret(
        self,
        dialogue: tuple[DialogueTurn, ...],
        grounding_context: GroundingContextSnapshot,
    ) -> IntentAssessment:
        """Return grounded intent or explicit questions without decomposing or executing Tasks."""
        schema: JSONObject = {
            "type": "object",
            "additionalProperties": False,
            "required": ["objective", "constraints", "assumptions", "open_questions"],
            "properties": {
                "objective": {
                    "type": "string",
                    "description": "The resolved user goal without optional added work.",
                },
                "constraints": {
                    "type": "array",
                    "description": "Confirmed user limitations, not inferred deployment facts.",
                    "items": {"type": "string"},
                },
                "assumptions": {
                    "type": "array",
                    "description": (
                        "Visible non-blocking interpretations that preserve the core goal."
                    ),
                    "items": {"type": "string"},
                },
                "open_questions": {
                    "type": "array",
                    "description": (
                        "Only blocking unresolved questions for Mission semantic commitment; "
                        "return an empty array when none remain."
                    ),
                    "items": {"type": "string"},
                },
            },
        }
        response = self._client._request(
            model=self._settings.llm.interpreter_model or self._settings.llm.model,
            instructions=self._client._load_prompt(self._settings.prompts.interpreter_path),
            input_text=json.dumps(
                {
                    "dialogue": [turn.to_json() for turn in dialogue],
                    "grounding_context": self._client._grounding_payload(grounding_context),
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            schema_name="mission_intent_v0",
            schema=schema,
            service_tier=self._settings.llm.interpreter_service_tier,
            cacheable_developer=self._settings.llm.interpreter_static_prefix_cache,
            reasoning_effort=self._settings.llm.interpreter_reasoning_effort,
        )
        return IntentAssessment.from_json(self._client._extract_output_json(response))
