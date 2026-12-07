"""Validate embodied passage, object-sighting, failure-episode, and scene-topology priors."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import cast

from mission.models import JSONObject, JSONValue

PASSAGE_STATE_SCHEMA = "roboguide.world.passage-state/v0.1"
OBJECT_SIGHTING_SCHEMA = "roboguide.memory.object-sighting/v0.1"
FAILURE_EPISODE_SCHEMA = "roboguide.memory.failure-episode/v0.1"
FAILURE_EPISODE_V2_SCHEMA = "roboguide.memory.failure-episode/v0.2"
PASSAGE_CLEARANCE_REASONS = frozenset(
    {"restriction_cleared", "active_inspection_open_all", "open_all_traffic"}
)
SCENE_TOPOLOGY_SCHEMA = "roboguide.world.scene-topology/v0.1"

EMBODIED_MEMORY_CONTENT_SCHEMAS: frozenset[str] = frozenset(
    {
        PASSAGE_STATE_SCHEMA,
        OBJECT_SIGHTING_SCHEMA,
        FAILURE_EPISODE_SCHEMA,
        FAILURE_EPISODE_V2_SCHEMA,
    }
)

MAX_EMBODIED_MEMORY_BYTES = 16 * 1024
MAX_SCENE_TOPOLOGY_BYTES = 128 * 1024

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")


class EmbodiedEvidenceError(ValueError):
    """Report malformed, out-of-bounds, or tampered embodied grounding evidence."""


def _require_object(value: object, label: str) -> JSONObject:
    """Require a string-keyed JSON object and reject other container shapes."""
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise EmbodiedEvidenceError(f"{label} must be a JSON object")
    return cast(JSONObject, value)


def _require_id(value: JSONValue, label: str) -> str:
    """Require a bounded ASCII identifier suitable for entity, region, and passage keys."""
    if not isinstance(value, str) or _ID_RE.fullmatch(value) is None:
        raise EmbodiedEvidenceError(f"{label} must be a bounded identifier")
    return value


def _require_nonblank_text(value: JSONValue, label: str, *, max_length: int = 128) -> str:
    """Require nonblank bounded text with no control characters."""
    if (
        not isinstance(value, str)
        or not value.strip()
        or value != value.strip()
        or len(value) > max_length
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
    ):
        raise EmbodiedEvidenceError(f"{label} must be trimmed text up to {max_length} chars")
    return value


def _optional_text(value: JSONValue, label: str, *, max_length: int = 128) -> str | None:
    """Validate an optional bounded text field when present and non-null."""
    if value is None:
        return None
    return _require_nonblank_text(value, label, max_length=max_length)


def _optional_id(value: JSONValue, label: str) -> str | None:
    """Validate an optional bounded identifier when present and non-null."""
    if value is None:
        return None
    return _require_id(value, label)


def _optional_digest(value: JSONValue, label: str) -> str | None:
    """Validate an optional canonical SHA-256 content digest."""
    if value is None:
        return None
    if not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None:
        raise EmbodiedEvidenceError(f"{label} must be a canonical sha256 digest")
    return value


def _nonnegative_int(value: JSONValue, label: str) -> int:
    """Require an exact non-boolean non-negative integer."""
    if type(value) is not int or value < 0:
        raise EmbodiedEvidenceError(f"{label} must be a non-negative integer")
    return value


def _positive_int(value: JSONValue, label: str) -> int:
    """Require an exact non-boolean strictly positive integer."""
    if type(value) is not int or value <= 0:
        raise EmbodiedEvidenceError(f"{label} must be a positive integer")
    return value


def _finite_number(value: JSONValue, label: str) -> float:
    """Require a finite JSON number and reject booleans or NaN/Infinity."""
    if type(value) not in {int, float} or not math.isfinite(cast(int | float, value)):
        raise EmbodiedEvidenceError(f"{label} must be a finite number")
    return float(cast(int | float, value))


def canonical_embodied_bytes(content: JSONObject, *, ensure_ascii: bool = True) -> bytes:
    """Encode the Connector wire form or the legacy literal UTF-8 form."""
    return json.dumps(
        content,
        ensure_ascii=ensure_ascii,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def validate_passage_state(
    value: object,
    *,
    expected_passage_id: str | None = None,
    require_memory_id: str | None = None,
) -> JSONObject:
    """Validate a `roboguide.world.passage-state/v0.1` payload for State or Memory use."""
    doc = _require_object(value, "passage state")
    required = {
        "schema_version",
        "passage_id",
        "status",
        "observer_entity_id",
        "source_node_id",
        "observed_at_ms",
        "sample_age_ms",
        "max_age_ms",
        "localization_verified",
        "motion_authorized",
    }
    optional = {
        "memory_id",
        "source_mission_id",
        "source_task_id",
        "reason",
        "artifact_digest",
    }
    if not required <= set(doc) <= (required | optional):
        raise EmbodiedEvidenceError("passage state fields do not match schema v0.1")
    if doc.get("schema_version") != PASSAGE_STATE_SCHEMA:
        raise EmbodiedEvidenceError("unsupported passage state schema_version")
    passage_id = _require_id(doc.get("passage_id"), "passage_id")
    if expected_passage_id is not None and passage_id != expected_passage_id:
        raise EmbodiedEvidenceError("passage_id does not match State object_id")
    if "memory_id" in doc:
        mem_id = _require_nonblank_text(doc["memory_id"], "memory_id")
        if require_memory_id is not None and mem_id != require_memory_id:
            raise EmbodiedEvidenceError("passage state memory_id differs from manifest")
    elif require_memory_id is not None:
        raise EmbodiedEvidenceError("passage state Memory content must include memory_id")
    status = doc.get("status")
    if status not in {"open", "closed", "blocked"}:
        raise EmbodiedEvidenceError("passage status must be open, closed, or blocked")
    _require_id(doc.get("observer_entity_id"), "observer_entity_id")
    _require_id(doc.get("source_node_id"), "source_node_id")
    _optional_text(doc.get("source_mission_id"), "source_mission_id")
    _optional_text(doc.get("source_task_id"), "source_task_id")
    _positive_int(doc.get("observed_at_ms"), "observed_at_ms")
    _nonnegative_int(doc.get("sample_age_ms"), "sample_age_ms")
    _positive_int(doc.get("max_age_ms"), "max_age_ms")
    _optional_text(doc.get("reason"), "reason", max_length=256)
    _optional_digest(doc.get("artifact_digest"), "artifact_digest")
    if doc.get("localization_verified") is not False or doc.get("motion_authorized") is not False:
        raise EmbodiedEvidenceError(
            "passage state observation cannot claim localization or motion authority"
        )
    return dict(doc)


def qualify_passage_state_for_world(
    object_ref: JSONObject,
    payload: JSONObject,
    *,
    stale: object,
    controller_observed_at_ms: JSONValue = None,
    local_read_elapsed_ms: int | None = None,
) -> bool:
    """Validate one World State passage record and compute true physical staleness.

    Returns True when the record must be marked Stale, preventing periodic polling
    of an unchanged local cache from disguising old physical measurements as Fresh.
    """
    if object_ref.get("object_type") != "passage":
        raise EmbodiedEvidenceError("passage state World record requires object_type=passage")
    object_id = _require_id(object_ref.get("object_id"), "State record.object.object_id")
    doc = validate_passage_state(payload.get("value"), expected_passage_id=object_id)
    if not isinstance(stale, bool):
        raise EmbodiedEvidenceError("passage state World record requires boolean stale flag")
    received_at_ms = payload.get("received_at_ms")
    valid_for_ms = payload.get("valid_for_ms")
    if (
        type(received_at_ms) is not int
        or received_at_ms < 0
        or type(valid_for_ms) is not int
        or valid_for_ms <= 0
    ):
        raise EmbodiedEvidenceError(
            "passage state World envelope requires nonnegative received_at_ms "
            "and positive valid_for_ms"
        )
    elapsed = max(0, local_read_elapsed_ms or 0)
    if controller_observed_at_ms is None:
        # Without the Controller query clock, retention since receipt is unknown: fail closed.
        return True
    if type(controller_observed_at_ms) is not int or controller_observed_at_ms < received_at_ms:
        raise EmbodiedEvidenceError("passage state Controller clock unavailable or rollback")
    retained_ms = (controller_observed_at_ms - received_at_ms) + elapsed
    sample_age_ms = cast(int, doc["sample_age_ms"]) + retained_ms
    max_age_ms = cast(int, doc["max_age_ms"])
    return bool(stale) or retained_ms >= valid_for_ms or sample_age_ms >= max_age_ms


def validate_object_sighting(value: object, *, memory_id: str) -> JSONObject:
    """Validate a `roboguide.memory.object-sighting/v0.1` Memory content payload."""
    doc = _require_object(value, "object sighting")
    required = {
        "schema_version",
        "memory_id",
        "sighting_id",
        "object_id",
        "object_category",
        "region_id",
        "observer_entity_id",
        "source_node_id",
        "source_mission_id",
        "source_task_id",
        "observed_at_ms",
        "confidence_label",
        "motion_authorized",
    }
    optional = {"map_id", "position_xy_m", "artifact_digest"}
    if not required <= set(doc) <= (required | optional):
        raise EmbodiedEvidenceError("object sighting fields do not match schema v0.1")
    if doc.get("schema_version") != OBJECT_SIGHTING_SCHEMA:
        raise EmbodiedEvidenceError("unsupported object sighting schema_version")
    if _require_nonblank_text(doc.get("memory_id"), "memory_id") != memory_id:
        raise EmbodiedEvidenceError("object sighting memory_id differs from manifest")
    _require_nonblank_text(doc.get("sighting_id"), "sighting_id")
    _require_id(doc.get("object_id"), "object_id")
    _require_nonblank_text(doc.get("object_category"), "object_category")
    _require_id(doc.get("region_id"), "region_id")
    _optional_text(doc.get("map_id"), "map_id")
    pos = doc.get("position_xy_m")
    if pos is not None:
        if not isinstance(pos, list) or len(pos) != 2:
            raise EmbodiedEvidenceError("position_xy_m must be a 2-element coordinate array")
        _finite_number(pos[0], "position_xy_m[0]")
        _finite_number(pos[1], "position_xy_m[1]")
    _require_id(doc.get("observer_entity_id"), "observer_entity_id")
    _require_id(doc.get("source_node_id"), "source_node_id")
    _require_nonblank_text(doc.get("source_mission_id"), "source_mission_id")
    _require_nonblank_text(doc.get("source_task_id"), "source_task_id")
    _positive_int(doc.get("observed_at_ms"), "observed_at_ms")
    if doc.get("confidence_label") not in {"high", "medium", "low"}:
        raise EmbodiedEvidenceError("confidence_label must be high, medium, or low")
    _optional_digest(doc.get("artifact_digest"), "artifact_digest")
    if doc.get("motion_authorized") is not False:
        raise EmbodiedEvidenceError("object sighting cannot grant motion authority")
    return dict(doc)


def validate_failure_episode(value: object, *, memory_id: str) -> JSONObject:
    """Validate a `roboguide.memory.failure-episode/v0.1` Memory content payload."""
    return _failure_episode(value, memory_id, scoped=False)


def validate_failure_episode_v2(
    value: object,
    *,
    memory_id: str,
    manifest_mission_id: str | None = None,
    manifest_task_id: str | None = None,
    manifest_execution_id: str | None = None,
) -> JSONObject:
    """Validate the scoped failure and any independently supplied original identities."""
    doc = _failure_episode(value, memory_id, scoped=True)
    for key, expected in (
        ("source_mission_id", manifest_mission_id),
        ("source_task_id", manifest_task_id),
        ("source_execution_id", manifest_execution_id),
    ):
        if expected is not None and doc[key] != expected:
            raise EmbodiedEvidenceError(f"{key} differs from manifest")
    return doc


def _failure_episode(value: object, memory_id: str, *, scoped: bool) -> JSONObject:
    """Validate shared fields and enforce the selected closed generation."""
    doc = _require_object(value, "failure episode")
    required = {
        "schema_version",
        "memory_id",
        "episode_id",
        "region_id",
        "operation_contract",
        "executor_entity_id",
        "robot_kind",
        "failure_category",
        "summary",
        "source_mission_id",
        "source_task_id",
        "recorded_at_ms",
    }
    optional = {"passage_id"}
    categories = {
        "passage_blocked",
        "localization_lost",
        "terrain_slip",
        "clearance_insufficient",
        "timeout",
    }
    if scoped:
        categories.update({"access_refused", "payload_constraint"})
        required.update(
            {"scene_id", "source_execution_id", "localization_verified", "motion_authorized"}
        )
        optional.update({"world_digest", "applicable_conditions", "physical_stop_verified"})
        scene = _require_nonblank_text(doc.get("scene_id"), "scene_id")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", scene):
            raise EmbodiedEvidenceError("invalid scene_id")
        _require_nonblank_text(
            doc.get("source_execution_id"), "source_execution_id", max_length=1024
        )
        _optional_digest(doc.get("world_digest"), "world_digest")
        if (
            doc.get("motion_authorized") is not False
            or doc.get("localization_verified") is not False
        ):
            raise EmbodiedEvidenceError("failure does not grant authority")
        if "physical_stop_verified" in doc and type(doc["physical_stop_verified"]) is not bool:
            raise EmbodiedEvidenceError("invalid physical stop flag")
        conditions = _require_object(doc.get("applicable_conditions", {}), "applicable_conditions")
        if len(conditions) > 8:
            raise EmbodiedEvidenceError("too many applicable conditions")
        for key, scalar in conditions.items():
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", key):
                raise EmbodiedEvidenceError("invalid condition key")
            if type(scalar) not in (str, bool, int) or isinstance(scalar, str) and len(scalar) > 64:
                raise EmbodiedEvidenceError("invalid condition value")
    if not required <= set(doc) <= (required | optional):
        raise EmbodiedEvidenceError("failure episode fields do not match schema v0.1")
    if doc.get("schema_version") != (
        FAILURE_EPISODE_V2_SCHEMA if scoped else FAILURE_EPISODE_SCHEMA
    ):
        raise EmbodiedEvidenceError("unsupported failure episode schema_version")
    if _require_nonblank_text(doc.get("memory_id"), "memory_id") != memory_id:
        raise EmbodiedEvidenceError("failure episode memory_id differs from manifest")
    _require_nonblank_text(doc.get("episode_id"), "episode_id")
    _require_id(doc.get("region_id"), "region_id")
    _optional_id(doc.get("passage_id"), "passage_id")
    _require_nonblank_text(doc.get("operation_contract"), "operation_contract")
    _require_id(doc.get("executor_entity_id"), "executor_entity_id")
    if not isinstance(doc.get("robot_kind"), str) or doc.get("robot_kind") not in {
        "quadruped",
        "wheeled",
        "drone",
        "manipulator",
        "other",
    }:
        raise EmbodiedEvidenceError("unsupported failure episode robot_kind")
    if (
        not isinstance(doc.get("failure_category"), str)
        or doc["failure_category"] not in categories
    ):
        raise EmbodiedEvidenceError("unsupported failure episode category")
    _require_nonblank_text(doc.get("summary"), "summary", max_length=256)
    _require_nonblank_text(doc.get("source_mission_id"), "source_mission_id")
    _require_nonblank_text(doc.get("source_task_id"), "source_task_id")
    _positive_int(doc.get("recorded_at_ms"), "recorded_at_ms")
    return dict(doc)


def validate_embodied_memory_content(
    payload_schema: str,
    kind: str,
    value: object,
    *,
    memory_id: str,
) -> JSONObject:
    """Dispatch validation for registered embodied Memory JSON content schemas."""
    if payload_schema == PASSAGE_STATE_SCHEMA:
        if kind != "experience":
            raise EmbodiedEvidenceError("passage state Memory requires kind=experience")
        return validate_passage_state(value, require_memory_id=memory_id)
    if payload_schema == OBJECT_SIGHTING_SCHEMA:
        if kind not in {"semantic", "experience"}:
            raise EmbodiedEvidenceError(
                "object sighting Memory requires semantic or experience kind"
            )
        return validate_object_sighting(value, memory_id=memory_id)
    if payload_schema == FAILURE_EPISODE_V2_SCHEMA and kind == "experience":
        return validate_failure_episode_v2(value, memory_id=memory_id)
    if payload_schema == FAILURE_EPISODE_SCHEMA:
        if kind != "experience":
            raise EmbodiedEvidenceError("failure episode Memory requires kind=experience")
        return validate_failure_episode(value, memory_id=memory_id)
    raise EmbodiedEvidenceError(f"unsupported embodied Memory schema: {payload_schema}")


@dataclass(frozen=True, slots=True)
class SceneRouteOption:
    """Represent one named route with explicit passage dependencies and detour waypoints."""

    route_id: str
    from_region: str
    to_region: str
    via_passages: tuple[str, ...]
    waypoints: tuple[str, ...]
    distance_m: float

    def to_json(self) -> JSONObject:
        """Serialize one validated topological route option."""
        return {
            "route_id": self.route_id,
            "from_region": self.from_region,
            "to_region": self.to_region,
            "via_passages": list(self.via_passages),
            "waypoints": list(self.waypoints),
            "distance_m": self.distance_m,
        }


@dataclass(frozen=True, slots=True)
class ScenePassageSpec:
    """Represent one named passage connecting two regions and its inspection target."""

    passage_id: str
    connects: tuple[str, str]
    inspect_target: str

    def to_json(self) -> JSONObject:
        """Serialize one validated passage specification."""
        return {
            "passage_id": self.passage_id,
            "connects": [self.connects[0], self.connects[1]],
            "inspect_target": self.inspect_target,
        }


@dataclass(frozen=True, slots=True)
class SceneTopologyEvidence:
    """Hold immutable named regions, passages, and explicit waypoint route options."""

    scene_id: str
    regions: tuple[tuple[str, str], ...]
    passages: tuple[ScenePassageSpec, ...]
    routes: tuple[SceneRouteOption, ...]

    @classmethod
    def from_json(cls, value: object) -> SceneTopologyEvidence:
        """Validate and freeze a `roboguide.world.scene-topology/v0.1` document."""
        doc = _require_object(value, "scene topology")
        if set(doc) != {"schema_version", "scene_id", "regions", "passages", "routes"}:
            raise EmbodiedEvidenceError("scene topology fields do not match schema v0.1")
        if doc.get("schema_version") != SCENE_TOPOLOGY_SCHEMA:
            raise EmbodiedEvidenceError("unsupported scene topology schema_version")
        scene_id = _require_id(doc.get("scene_id"), "scene_id")
        raw_regions = doc.get("regions")
        if not isinstance(raw_regions, list) or not raw_regions:
            raise EmbodiedEvidenceError("scene topology requires at least one region")
        seen_regions: set[str] = set()
        regions: list[tuple[str, str]] = []
        for entry in raw_regions:
            reg = _require_object(entry, "scene region")
            if set(reg) != {"region_id", "label"}:
                raise EmbodiedEvidenceError("scene region requires region_id and label")
            rid = _require_id(reg.get("region_id"), "region_id")
            if rid in seen_regions:
                raise EmbodiedEvidenceError(f"duplicate region_id in topology: {rid}")
            seen_regions.add(rid)
            regions.append((rid, _require_nonblank_text(reg.get("label"), "label")))

        raw_passages = doc.get("passages")
        if not isinstance(raw_passages, list):
            raise EmbodiedEvidenceError("scene topology passages must be an array")
        seen_passages: set[str] = set()
        passages: list[ScenePassageSpec] = []
        for entry in raw_passages:
            psg = _require_object(entry, "scene passage")
            if set(psg) != {"passage_id", "connects", "inspect_target"}:
                raise EmbodiedEvidenceError("scene passage fields invalid")
            pid = _require_id(psg.get("passage_id"), "passage_id")
            if pid in seen_passages:
                raise EmbodiedEvidenceError(f"duplicate passage_id in topology: {pid}")
            seen_passages.add(pid)
            conn = psg.get("connects")
            if not isinstance(conn, list) or len(conn) != 2:
                raise EmbodiedEvidenceError("passage connects must name exactly two regions")
            r_a = _require_id(conn[0], "connects[0]")
            r_b = _require_id(conn[1], "connects[1]")
            if r_a not in seen_regions or r_b not in seen_regions:
                raise EmbodiedEvidenceError("passage connects references undeclared region")
            target = _require_id(psg.get("inspect_target"), "inspect_target")
            passages.append(ScenePassageSpec(pid, (r_a, r_b), target))

        raw_routes = doc.get("routes")
        if not isinstance(raw_routes, list):
            raise EmbodiedEvidenceError("scene topology routes must be an array")
        seen_routes: set[str] = set()
        routes: list[SceneRouteOption] = []
        for entry in raw_routes:
            rt = _require_object(entry, "scene route")
            if set(rt) != {
                "route_id",
                "from_region",
                "to_region",
                "via_passages",
                "waypoints",
                "distance_m",
            }:
                raise EmbodiedEvidenceError("scene route fields invalid")
            route_id = _require_id(rt.get("route_id"), "route_id")
            if route_id in seen_routes:
                raise EmbodiedEvidenceError(f"duplicate route_id in topology: {route_id}")
            seen_routes.add(route_id)
            from_reg = _require_id(rt.get("from_region"), "from_region")
            to_reg = _require_id(rt.get("to_region"), "to_region")
            if from_reg not in seen_regions or to_reg not in seen_regions:
                raise EmbodiedEvidenceError("scene route references undeclared region")
            raw_via = rt.get("via_passages")
            if not isinstance(raw_via, list):
                raise EmbodiedEvidenceError("via_passages must be an array")
            via_passages = tuple(_require_id(p, "via_passage") for p in raw_via)
            if any(p not in seen_passages for p in via_passages):
                raise EmbodiedEvidenceError("route references undeclared passage_id")
            raw_wps = rt.get("waypoints")
            if not isinstance(raw_wps, list) or not raw_wps:
                raise EmbodiedEvidenceError("waypoints must be a non-empty array")
            waypoints = tuple(_require_id(w, "waypoint") for w in raw_wps)
            dist = _finite_number(rt.get("distance_m"), "distance_m")
            if dist <= 0:
                raise EmbodiedEvidenceError("route distance_m must be positive")
            routes.append(
                SceneRouteOption(
                    route_id=route_id,
                    from_region=from_reg,
                    to_region=to_reg,
                    via_passages=via_passages,
                    waypoints=waypoints,
                    distance_m=round(dist, 3),
                )
            )
        return cls(
            scene_id=scene_id,
            regions=tuple(regions),
            passages=tuple(passages),
            routes=tuple(routes),
        )

    def to_json(self) -> JSONObject:
        """Serialize the frozen scene topology into its canonical schema form."""
        return {
            "schema_version": SCENE_TOPOLOGY_SCHEMA,
            "scene_id": self.scene_id,
            "regions": [{"region_id": rid, "label": label} for rid, label in self.regions],
            "passages": [p.to_json() for p in self.passages],
            "routes": [r.to_json() for r in self.routes],
        }

    def known_identifiers(self) -> frozenset[str]:
        """Return all canonical region, passage, and waypoint identifiers in this topology."""
        names: set[str] = {r[0] for r in self.regions}
        names.update(r[1] for r in self.regions)
        for p in self.passages:
            names.add(p.passage_id)
            names.add(p.inspect_target)
        for rt in self.routes:
            names.update(rt.waypoints)
        return frozenset(names)
