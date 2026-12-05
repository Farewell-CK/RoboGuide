"""Execution state machine, readiness, telemetry, and safe-state adapter for PiPER."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from piper_workbench.backends.base import ArmBackend, HardwareSnapshot
from piper_workbench.ik import plan_top_down_grasp, solve_top_down_ik
from piper_workbench.kinematics import JOINT_NAMES, PiperKinematics
from piper_workbench.poses import PoseLibrary
from piper_workbench.safety import SafetyConfig, SafetyGuard, SafetyViolationError
from piper_workbench.vision.pipeline import VisionError, VisionGraspPipeline

LOG = logging.getLogger("roboguide.piper_adapter")

SAFE_STATE_SCHEMA = "roboguide.safe-state-observation/v0.2"
PROGRESS_SCHEMA = "roboguide.execution-progress/v0.1"
SUPPORTED_OPERATIONS: tuple[str, ...] = (
    "manipulation.home@v1",
    "manipulation.move_joint@v1",
    "manipulation.gripper@v1",
    "manipulation.pick_and_place@v1",
    "manipulation.move_cartesian@v1",
    "manipulation.pick_object@v1",
)
TERMINAL_STATES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})


class IntegrationError(ValueError):
    """Raised when an HTTP workflow request violates the local adapter contract."""


@dataclass
class ExecutionRecord:
    """Durable local record of one RoboGuide operation invocation."""

    execution_id: str
    attempt_id: str
    execution_generation: int | None
    operation: str
    parameters: dict[str, Any]
    state: str  # ACCEPTED | RUNNING | COMPLETED | FAILED | CANCELLED
    detail: str
    created_at_ns: int
    updated_at_ns: int
    stage_epoch: int = 0
    completed_units: int | None = None
    cancel_requested: bool = False
    safe_stop_settled_at_ns: int | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    worker: threading.Thread | None = None


def _parse_operation(invocation: dict[str, Any]) -> str:
    op = invocation.get("operation")
    if isinstance(op, str) and op in SUPPORTED_OPERATIONS:
        return op
    if isinstance(op, dict):
        ns = op.get("namespace")
        name = op.get("name")
        ver = op.get("version")
        if all(isinstance(v, str) and v for v in (ns, name, ver)):
            canonical = f"{ns}.{name}@{ver}"
            if canonical in SUPPORTED_OPERATIONS:
                return canonical
    raise IntegrationError(f"unsupported or missing operation: {op!r}")


def _split_operation_ref(operation: str) -> dict[str, str]:
    ns_name, version = operation.rsplit("@", 1)
    namespace, name = ns_name.rsplit(".", 1)
    return {"namespace": namespace, "name": name, "version": version}


def _parse_optional_bool(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
    raise SafetyViolationError("INVALID_BOOLEAN_PARAM", f"invalid boolean value: {value!r}")


def _parse_finite_float(
    parameters: dict[str, Any],
    key: str,
    *,
    default: float | None = None,
    required: bool = False,
) -> float | None:
    raw = parameters.get(key)
    if raw is None:
        if required:
            raise SafetyViolationError("MISSING_CARTESIAN_PARAM", f"missing required numeric parameter `{key}`")
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise SafetyViolationError("INVALID_CARTESIAN_PARAM", f"`{key}` must be numeric, got {raw!r}")
    val = float(raw)
    if not math.isfinite(val):
        raise SafetyViolationError("INVALID_CARTESIAN_PARAM", f"`{key}` must be finite, got {raw!r}")
    return val


def _parse_joint_vector(parameters: dict[str, Any], poses: PoseLibrary) -> tuple[float, ...]:
    """Resolve joint target from named ``pose``, ``joints_rad`` list/string, or scalar ``j1..j6``."""
    pose_name = parameters.get("pose")
    if pose_name is not None:
        if not isinstance(pose_name, str) or not pose_name.strip():
            raise SafetyViolationError("INVALID_POSE_NAME", f"pose must be a non-empty string: {pose_name!r}")
        return poses.get(pose_name.strip()).joints_rad

    raw_joints = parameters.get("joints_rad")
    if raw_joints is not None:
        if isinstance(raw_joints, (list, tuple)):
            return tuple(float(v) for v in raw_joints)
        if isinstance(raw_joints, str):
            text = raw_joints.strip()
            if text.startswith("["):
                parsed = json.loads(text)
                if not isinstance(parsed, list):
                    raise SafetyViolationError("INVALID_JOINT_VECTOR", "joints_rad JSON must be a list")
                return tuple(float(v) for v in parsed)
            tokens = [tok.strip() for tok in text.split(",") if tok.strip()]
            return tuple(float(tok) for tok in tokens)
        raise SafetyViolationError("INVALID_JOINT_VECTOR", f"unsupported joints_rad format: {raw_joints!r}")

    if any(f"j{i}" in parameters for i in range(1, 7)):
        values: list[float] = []
        for i in range(1, 7):
            key = f"j{i}"
            if key not in parameters:
                raise SafetyViolationError("MISSING_JOINT_PARAM", f"missing joint scalar `{key}`")
            raw = parameters[key]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise SafetyViolationError("INVALID_JOINT_PARAM", f"`{key}` must be numeric, got {raw!r}")
            values.append(float(raw))
        return tuple(values)

    raise SafetyViolationError(
        "MISSING_JOINT_TARGET",
        "move_joint requires `pose`, `joints_rad`, or scalar `j1`..`j6`",
    )


class PiperAdapter:
    """Thin RoboGuide Local EAIOS adapter for AgileX PiPER."""

    def __init__(
        self,
        *,
        backend: ArmBackend,
        safety_guard: SafetyGuard,
        poses: PoseLibrary,
        node_id: str = "piper-arm-01",
        vision: VisionGraspPipeline | None = None,
    ) -> None:
        self.backend = backend
        self.safety_guard = safety_guard
        self.poses = poses
        self.node_id = node_id
        self.vision = vision

        self._lock = threading.RLock()
        self._executions: dict[str, ExecutionRecord] = {}
        self._attempt_to_execution: dict[str, str] = {}
        self._active_execution_id: str | None = None
        self._last_safe_state_ns: int | None = None
        self._vision_error: str | None = None
        self._last_vision_localization: dict[str, object] | None = None

    @property
    def kinematics(self) -> PiperKinematics:
        """Return the URDF kinematics model backing safety checks."""
        return self.safety_guard.kinematics

    def start(self) -> None:
        """Connect to the configured backend (and optional vision camera) without moving the arm."""
        self.backend.connect()
        if self.vision is not None:
            try:
                self.vision.start()
                self._vision_error = None
            except Exception as exc:  # noqa: BLE001
                self._vision_error = str(exc)
                LOG.warning(
                    "Vision subsystem failed to start (%s); manipulation.pick_object@v1 will report UNAVAILABLE",
                    exc,
                )

    def stop(self) -> None:
        """Cancel any active motion via HOLD (never DisableArm) and close transport + camera."""
        with self._lock:
            active_id = self._active_execution_id
        if active_id is not None:
            try:
                self.cancel({"execution_id": active_id})
            except IntegrationError:
                pass
        if self.vision is not None:
            try:
                self.vision.stop()
            except Exception:  # noqa: BLE001
                LOG.warning("Vision subsystem stop raised", exc_info=True)
        self.backend.close()

    def reload_poses(self, path: Path | None = None) -> dict[str, Any]:
        """Reload ``poses.yaml`` with fail-closed safety validation (zero code change)."""
        target = path or self.poses.source_path
        if target is None:
            raise IntegrationError("no pose file path configured for reload")
        reloaded = PoseLibrary.from_yaml(target, self.safety_guard)
        with self._lock:
            self.poses = reloaded
        return reloaded.as_dict()

    def _is_snapshot_safe_stopped(self, snap: HardwareSnapshot) -> bool:
        """Check whether live hardware snapshot proves stationary safe posture."""
        if not snap.connected:
            return False
        if snap.moving:
            return False
        if not all(math.isfinite(v) for v in snap.joint_velocities_rad_s):
            return False
        if snap.max_joint_speed_rad_s > self.safety_guard.config.stop_velocity_eps_rad_s:
            return False
        # Safe posture is either actively holding torque OR verified disabled at rest.
        return snap.holding or (not snap.enabled)

    def health(self) -> dict[str, object]:
        """Serve ``GET /v1/health`` for RoboGuide LocalSystem health observation."""
        snap = self.backend.read_state()
        if not snap.connected:
            return {
                "state": "OFFLINE",
                "detail": snap.detail or f"backend {snap.backend_name} disconnected",
                "backend": snap.backend_name,
            }
        if snap.has_fault:
            return {
                "state": "DEGRADED",
                "detail": f"hardware fault codes active: {snap.fault_codes}",
                "backend": snap.backend_name,
            }
        return {
            "state": "ONLINE",
            "detail": f"{snap.backend_name} connected ({snap.control_mode})",
            "backend": snap.backend_name,
        }

    def readiness(self, operation: str | None = None) -> dict[str, object]:
        """Serve ``GET /v1/capabilities/<contract>`` per-capability readiness."""
        if operation is not None and operation not in SUPPORTED_OPERATIONS:
            return {
                "state": "UNAVAILABLE",
                "detail": f"unknown capability contract `{operation}`",
            }
        snap = self.backend.read_state()
        if not snap.connected:
            return {
                "state": "UNAVAILABLE",
                "detail": f"backend {snap.backend_name} offline: {snap.detail}",
            }
        if snap.has_fault:
            return {
                "state": "UNAVAILABLE",
                "detail": f"hardware faults active: {snap.fault_codes}",
            }
        if operation == "manipulation.pick_and_place@v1":
            required = ("pick_above", "pick", "place_above", "place", "home")
            missing = [p for p in required if p not in self.poses.names()]
            if missing:
                return {
                    "state": "UNAVAILABLE",
                    "detail": f"missing semantic poses for pick_and_place: {missing}",
                }
        if operation == "manipulation.pick_object@v1":
            if self.vision is None:
                return {
                    "state": "UNAVAILABLE",
                    "detail": "vision pipeline not configured (start with --camera mock|gemini336l)",
                }
            if not self.vision.is_ready():
                return {
                    "state": "UNAVAILABLE",
                    "detail": f"vision camera offline: {self._vision_error or 'not connected'}",
                }
        return {
            "state": "READY",
            "detail": f"{operation or 'manipulation'} ready on {snap.backend_name} "
            f"(speed_cap<={self.safety_guard.config.max_speed_percent}%)",
        }

    def vision_status(self) -> dict[str, object]:
        """Serve ``GET /v1/vision/status`` (read-only camera, detector & calibration state)."""
        with self._lock:
            last_loc = dict(self._last_vision_localization) if self._last_vision_localization is not None else None
        if self.vision is None:
            return {
                "enabled": False,
                "ready": False,
                "error": self._vision_error or "vision pipeline disabled (--camera none)",
                "pipeline": None,
                "last_localization": last_loc,
            }
        return {
            "enabled": True,
            "ready": self.vision.is_ready(),
            "error": self._vision_error,
            "pipeline": self.vision.status(),
            "last_localization": last_loc,
        }

    def dry_run_ik(self, request: object) -> dict[str, object]:
        """Serve ``POST /v1/ik/solve`` — compute & validate IK WITHOUT moving the arm."""
        if not isinstance(request, dict):
            raise IntegrationError("ik/solve body must be a JSON object")
        x = _parse_finite_float(request, "x", required=True)
        y = _parse_finite_float(request, "y", required=True)
        z = _parse_finite_float(request, "z", required=True)
        assert x is not None and y is not None and z is not None
        yaw_rad = _parse_finite_float(request, "yaw_rad", default=0.0) or 0.0
        max_tilt = _parse_finite_float(request, "max_radial_tilt_deg", default=35.0) or 35.0
        approach_h = _parse_finite_float(request, "approach_height_m", default=None)

        snap = self.backend.read_state()
        ref = snap.joints_rad if snap.connected else None

        if approach_h is not None:
            plan = plan_top_down_grasp(
                self.kinematics,
                self.safety_guard,
                (x, y, z),
                grasp_yaw_rad=yaw_rad,
                approach_height_m=approach_h,
                start_joints=ref,
                max_radial_tilt_deg=max_tilt,
            )
            return {
                "dry_run": True,
                "mode": "top_down_grasp_plan",
                "target_xyz_m": [round(v, 5) for v in plan.target_xyz],
                "approach_xyz_m": [round(v, 5) for v in plan.approach_xyz],
                "effective_yaw_rad": round(plan.yaw_rad, 4),
                "pre_grasp": {
                    "joints_rad": [round(v, 6) for v in plan.pre_grasp.joints_rad],
                    "position_error_mm": round(plan.pre_grasp.position_error_m * 1000.0, 3),
                    "orientation_error_deg": round(math.degrees(plan.pre_grasp.orientation_error_rad), 3),
                    "min_link_z_m": round(plan.pre_grasp.links.min_z, 4),
                },
                "grasp": {
                    "joints_rad": [round(v, 6) for v in plan.grasp.joints_rad],
                    "position_error_mm": round(plan.grasp.position_error_m * 1000.0, 3),
                    "orientation_error_deg": round(math.degrees(plan.grasp.orientation_error_rad), 3),
                    "min_link_z_m": round(plan.grasp.links.min_z, 4),
                },
            }

        sol, eff_yaw, tilt_deg = solve_top_down_ik(
            self.kinematics,
            self.safety_guard,
            (x, y, z),
            grasp_yaw_rad=yaw_rad,
            reference_joints=ref,
            max_radial_tilt_deg=max_tilt,
        )
        if ref is not None:
            self.safety_guard.validate_trajectory_segment(ref, sol.joints_rad)
        return {
            "dry_run": True,
            "mode": "single_pose",
            "target_xyz_m": [round(x, 5), round(y, 5), round(z, 5)],
            "effective_yaw_rad": round(eff_yaw, 4),
            "radial_tilt_deg": round(tilt_deg, 2),
            "joints_rad": [round(v, 6) for v in sol.joints_rad],
            "position_error_mm": round(sol.position_error_m * 1000.0, 3),
            "orientation_error_deg": round(math.degrees(sol.orientation_error_rad), 3),
            "min_link_z_m": round(sol.links.min_z, 4),
            "iterations": sol.iterations,
        }

    def dry_run_detect(self, request: object) -> dict[str, object]:
        """Serve ``POST /v1/vision/detect`` — localize object & verify grasp IK WITHOUT moving."""
        if not isinstance(request, dict):
            raise IntegrationError("vision/detect body must be a JSON object")
        if self.vision is None or not self.vision.is_ready():
            raise VisionError(self._vision_error or "vision pipeline is not enabled or camera is offline")
        target = request.get("target_object")
        if not isinstance(target, str) or not target.strip():
            raise IntegrationError("vision/detect requires non-empty `target_object` string")
        z_offset_m = _parse_finite_float(request, "z_offset_m", default=0.0) or 0.0
        approach_h = _parse_finite_float(request, "approach_height_m", default=0.09) or 0.09
        solve_ik_flag = _parse_optional_bool(request.get("solve_ik"), default=True)

        loc = self.vision.localize(
            target.strip(),
            safety_guard=self.safety_guard,
            z_offset_m=z_offset_m,
        )
        result: dict[str, object] = {
            "dry_run": True,
            "localization": loc.as_dict(),
        }
        if self.safety_guard.config.drop_zone is not None and loc.p_base_m[1] >= 0.30:
            result["drop_zone_check"] = self.safety_guard.compute_drop_zone_correction(
                loc.p_base_m[0], loc.p_base_m[1], loc.p_base_m[2]
            )
        if solve_ik_flag:
            snap = self.backend.read_state()
            ref = snap.joints_rad if snap.connected else None
            plan = plan_top_down_grasp(
                self.kinematics,
                self.safety_guard,
                loc.p_base_m,
                grasp_yaw_rad=loc.grasp_yaw_rad,
                approach_height_m=approach_h,
                start_joints=ref,
            )
            result["grasp_plan"] = {
                "reachable": True,
                "target_xyz_m": [round(v, 5) for v in plan.target_xyz],
                "approach_xyz_m": [round(v, 5) for v in plan.approach_xyz],
                "effective_yaw_rad": round(plan.yaw_rad, 4),
                "pre_grasp_joints_rad": [round(v, 6) for v in plan.pre_grasp.joints_rad],
                "grasp_joints_rad": [round(v, 6) for v in plan.grasp.joints_rad],
                "grasp_pos_error_mm": round(plan.grasp.position_error_m * 1000.0, 3),
                "pre_grasp_pos_error_mm": round(plan.pre_grasp.position_error_m * 1000.0, 3),
            }
        with self._lock:
            self._last_vision_localization = loc.as_dict()
        return result

    def state(self) -> dict[str, object]:
        """Serve ``GET /v1/state`` with 6-DoF joints, gripper, FK, faults, and safe_state."""
        snap = self.backend.read_state()
        fk = self.kinematics.forward_kinematics(snap.joints_rad)
        safe_stopped = self._is_snapshot_safe_stopped(snap)
        with self._lock:
            active = (
                self._executions.get(self._active_execution_id)
                if self._active_execution_id is not None
                else None
            )
            active_summary = (
                {
                    "execution_id": active.execution_id,
                    "attempt_id": active.attempt_id,
                    "operation": active.operation,
                    "state": active.state,
                    "detail": active.detail,
                }
                if active is not None
                else None
            )
        return {
            "node_id": self.node_id,
            "backend": snap.backend_name,
            "connected": snap.connected,
            "enabled": snap.enabled,
            "holding": snap.holding,
            "moving": snap.moving,
            "control_mode": snap.control_mode,
            "detail": snap.detail,
            "joints_rad": {
                name: round(val, 6) for name, val in zip(JOINT_NAMES, snap.joints_rad)
            },
            "joint_velocities_rad_s": {
                name: round(val, 6)
                for name, val in zip(JOINT_NAMES, snap.joint_velocities_rad_s)
            },
            "gripper": {
                "width_m": round(snap.gripper_width_m, 6),
                "effort_nm": round(snap.gripper_effort_nm, 4),
            },
            "forward_kinematics_m": fk.as_dict(),
            "fault_codes": dict(snap.fault_codes),
            "has_fault": snap.has_fault,
            "bus_voltage_v": snap.bus_voltage_v,
            "safe_state": {
                "stopped_and_safe": safe_stopped,
                "max_joint_speed_rad_s": round(snap.max_joint_speed_rad_s, 6),
                "velocity_eps_rad_s": self.safety_guard.config.stop_velocity_eps_rad_s,
                "torque_holding": snap.holding and snap.enabled,
                "observed_at_monotonic_ns": snap.observed_at_monotonic_ns,
            },
            "safety_policy": self.safety_guard.describe(),
            "vision": self.vision_status(),
            "active_execution": active_summary,
            "available_poses": self.poses.names(),
            "extras": dict(snap.extras),
        }

    def accept(self, request: object) -> dict[str, object]:
        """Durably accept one invocation and perform fail-closed safety pre-checks."""
        if not isinstance(request, dict):
            raise IntegrationError("request body must be a JSON object")
        invocation = request.get("invocation")
        if not isinstance(invocation, dict):
            raise IntegrationError("request must contain an `invocation` object")

        operation = _parse_operation(invocation)
        raw_attempt = invocation.get("attempt_id") or request.get("attempt_id")
        if raw_attempt is None or not isinstance(raw_attempt, str) or not raw_attempt.strip():
            attempt_id = f"local-{uuid.uuid4().hex[:12]}"
        else:
            attempt_id = raw_attempt.strip()

        raw_gen = invocation.get("execution_generation")
        execution_generation: int | None = None
        if isinstance(raw_gen, int) and not isinstance(raw_gen, bool) and raw_gen >= 1:
            execution_generation = raw_gen

        raw_params = invocation.get("parameters")
        if raw_params is None:
            parameters: dict[str, Any] = {}
        elif isinstance(raw_params, dict):
            parameters = dict(raw_params)
        else:
            raise IntegrationError("invocation.parameters must be an object")

        now_ns = time.monotonic_ns()

        with self._lock:
            existing_id = self._attempt_to_execution.get(attempt_id)
            if existing_id is not None:
                existing = self._executions[existing_id]
                return {
                    "execution_id": existing.execution_id,
                    "state": existing.state,
                    "rejected": existing.state == "FAILED",
                    "detail": existing.detail,
                }

            if self._active_execution_id is not None:
                active = self._executions.get(self._active_execution_id)
                if active is not None and active.state not in TERMINAL_STATES:
                    raise IntegrationError(
                        f"arm is busy with active execution `{active.execution_id}` ({active.operation})"
                    )
                self._active_execution_id = None

            execution_id = f"piper-exec-{uuid.uuid4().hex[:12]}"
            # Pre-validate safety constraints BEFORE accepting into RUNNING so
            # out-of-bounds commands fail closed with zero hardware motion.
            try:
                self._prevalidate_operation(operation, parameters)
            except SafetyViolationError as exc:
                record = ExecutionRecord(
                    execution_id=execution_id,
                    attempt_id=attempt_id,
                    execution_generation=execution_generation,
                    operation=operation,
                    parameters=parameters,
                    state="FAILED",
                    detail=str(exc),
                    created_at_ns=now_ns,
                    updated_at_ns=now_ns,
                    safe_stop_settled_at_ns=now_ns,
                )
                self._executions[execution_id] = record
                self._attempt_to_execution[attempt_id] = execution_id
                LOG.warning(
                    "Fail-closed rejected %s (attempt=%s): %s",
                    operation,
                    attempt_id,
                    exc,
                )
                return {
                    "execution_id": execution_id,
                    "state": "FAILED",
                    "rejected": True,
                    "detail": str(exc),
                }

            record = ExecutionRecord(
                execution_id=execution_id,
                attempt_id=attempt_id,
                execution_generation=execution_generation,
                operation=operation,
                parameters=parameters,
                state="ACCEPTED",
                detail=f"accepted {operation}",
                created_at_ns=now_ns,
                updated_at_ns=now_ns,
            )
            self._executions[execution_id] = record
            self._attempt_to_execution[attempt_id] = execution_id
            self._active_execution_id = execution_id
            return {
                "execution_id": execution_id,
                "state": "ACCEPTED",
                "rejected": False,
                "detail": record.detail,
            }

    def _prevalidate_operation(self, operation: str, parameters: dict[str, Any]) -> None:
        """Fail-closed validation of all parameters, limits, speeds, and FK waypoints."""
        snap = self.backend.read_state()
        if not snap.connected:
            raise SafetyViolationError("BACKEND_OFFLINE", f"backend {snap.backend_name} is offline")
        if snap.has_fault:
            raise SafetyViolationError("HARDWARE_FAULT", f"active hardware faults: {snap.fault_codes}")

        self.safety_guard.validate_speed(parameters.get("speed_percent"))

        if operation == "manipulation.home@v1":
            pose_name = str(parameters.get("pose", "home")).strip()
            pose = self.poses.get(pose_name)
            self.safety_guard.validate_trajectory_segment(snap.joints_rad, pose.joints_rad)
            if pose.gripper_width_m is not None:
                self.safety_guard.validate_gripper(pose.gripper_width_m)
            return

        if operation == "manipulation.move_joint@v1":
            target = _parse_joint_vector(parameters, self.poses)
            self.safety_guard.validate_trajectory_segment(snap.joints_rad, target)
            return

        if operation == "manipulation.gripper@v1":
            width_m, effort_nm = self._resolve_gripper_params(parameters)
            self.safety_guard.validate_gripper(width_m, effort_nm)
            return

        if operation == "manipulation.pick_and_place@v1":
            open_w = float(parameters.get("open_width_m", 0.060))
            grasp_w = float(parameters.get("grasp_width_m", 0.015))
            effort = parameters.get("effort_nm", 0.8)
            self.safety_guard.validate_gripper(open_w, float(effort) if effort is not None else None)
            self.safety_guard.validate_gripper(grasp_w, float(effort) if effort is not None else None)

            seq_names = (
                str(parameters.get("pick_above_pose", "pick_above")),
                str(parameters.get("pick_pose", "pick")),
                str(parameters.get("pick_above_pose", "pick_above")),
                str(parameters.get("place_above_pose", "place_above")),
                str(parameters.get("place_pose", "place")),
                str(parameters.get("place_above_pose", "place_above")),
                str(parameters.get("return_pose", "home")),
            )
            prev = snap.joints_rad
            for pname in seq_names:
                pose = self.poses.get(pname)
                self.safety_guard.validate_trajectory_segment(prev, pose.joints_rad)
                prev = pose.joints_rad
            return

        if operation == "manipulation.move_cartesian@v1":
            x = _parse_finite_float(parameters, "x", required=True)
            y = _parse_finite_float(parameters, "y", required=True)
            z = _parse_finite_float(parameters, "z", required=True)
            assert x is not None and y is not None and z is not None
            yaw_rad = _parse_finite_float(parameters, "yaw_rad", default=0.0) or 0.0
            max_tilt = _parse_finite_float(parameters, "max_radial_tilt_deg", default=35.0) or 35.0
            sol, _, _ = solve_top_down_ik(
                self.kinematics,
                self.safety_guard,
                (x, y, z),
                grasp_yaw_rad=yaw_rad,
                reference_joints=snap.joints_rad,
                max_radial_tilt_deg=max_tilt,
            )
            self.safety_guard.validate_trajectory_segment(snap.joints_rad, sol.joints_rad)
            return

        if operation == "manipulation.pick_object@v1":
            approach_h = _parse_finite_float(parameters, "approach_height_m", default=0.09)
            assert approach_h is not None
            if not (0.02 <= approach_h <= 0.25):
                raise SafetyViolationError(
                    "INVALID_APPROACH_HEIGHT",
                    f"approach_height_m must be within [0.02, 0.25] m, got {approach_h}",
                )
            z_offset = _parse_finite_float(parameters, "z_offset_m", default=0.0)
            assert z_offset is not None
            if not (-0.10 <= z_offset <= 0.10):
                raise SafetyViolationError(
                    "INVALID_Z_OFFSET",
                    f"z_offset_m must be within [-0.10, 0.10] m, got {z_offset}",
                )
            default_open = min(0.080, self.safety_guard.config.gripper_max_m)
            open_w = _parse_finite_float(parameters, "open_width_m", default=default_open)
            assert open_w is not None
            effort = _parse_finite_float(parameters, "effort_nm", default=0.8)
            self.safety_guard.validate_gripper(open_w, effort)
            grasp_w = _parse_finite_float(parameters, "grasp_width_m", default=None)
            if grasp_w is not None:
                self.safety_guard.validate_gripper(grasp_w, effort)

            target_obj = parameters.get("target_object")
            has_xyz = any(k in parameters and parameters[k] is not None for k in ("x", "y", "z"))
            if target_obj is not None and isinstance(target_obj, str) and target_obj.strip():
                if self.vision is None or not self.vision.is_ready():
                    raise SafetyViolationError(
                        "VISION_UNAVAILABLE",
                        f"vision pipeline is offline ({self._vision_error or 'not configured'})",
                    )
            elif has_xyz:
                x = _parse_finite_float(parameters, "x", required=True)
                y = _parse_finite_float(parameters, "y", required=True)
                z = _parse_finite_float(parameters, "z", required=True)
                assert x is not None and y is not None and z is not None
                yaw_rad = _parse_finite_float(parameters, "yaw_rad", default=0.0) or 0.0
                plan_top_down_grasp(
                    self.kinematics,
                    self.safety_guard,
                    (x, y, z + z_offset),
                    grasp_yaw_rad=yaw_rad,
                    approach_height_m=approach_h,
                    start_joints=snap.joints_rad,
                )
            else:
                raise SafetyViolationError(
                    "MISSING_PICK_TARGET",
                    "pick_object requires `target_object` (vision) or explicit scalar `x`, `y`, `z`",
                )

            skip_place = _parse_optional_bool(parameters.get("skip_place"), default=False)
            if not skip_place:
                place_target = parameters.get("place_target")
                has_place_xyz = any(
                    k in parameters and parameters[k] is not None for k in ("place_x", "place_y", "place_z")
                )
                if place_target is not None and isinstance(place_target, str) and place_target.strip():
                    if self.vision is None or not self.vision.is_ready():
                        raise SafetyViolationError(
                            "VISION_UNAVAILABLE",
                            "place_target requires an online vision pipeline",
                        )
                elif has_place_xyz:
                    px = _parse_finite_float(parameters, "place_x", required=True)
                    py = _parse_finite_float(parameters, "place_y", required=True)
                    pz = _parse_finite_float(parameters, "place_z", required=True)
                    assert px is not None and py is not None and pz is not None
                    plan_top_down_grasp(
                        self.kinematics,
                        self.safety_guard,
                        (px, py, pz),
                        grasp_yaw_rad=_parse_finite_float(parameters, "place_yaw_rad", default=0.0) or 0.0,
                        approach_height_m=approach_h,
                    )
                else:
                    self.poses.get(str(parameters.get("place_above_pose", "place_above")))
                    self.poses.get(str(parameters.get("place_pose", "place")))

            self.poses.get(str(parameters.get("return_pose", "home")))
            return

        raise SafetyViolationError("UNSUPPORTED_OPERATION", f"unsupported operation `{operation}`")

    def _resolve_gripper_params(self, parameters: dict[str, Any]) -> tuple[float, float | None]:
        effort_raw = parameters.get("effort_nm")
        effort = float(effort_raw) if effort_raw is not None else None
        if "width_m" in parameters and parameters["width_m"] is not None:
            raw_w = parameters["width_m"]
            if isinstance(raw_w, bool) or not isinstance(raw_w, (int, float)):
                raise SafetyViolationError("INVALID_GRIPPER_WIDTH", f"width_m must be numeric: {raw_w!r}")
            return float(raw_w), effort

        action = str(parameters.get("action", "open")).strip().lower()
        if action == "open":
            return min(0.065, self.safety_guard.config.gripper_max_m), effort
        if action == "close":
            return 0.005, effort
        raise SafetyViolationError(
            "INVALID_GRIPPER_ACTION",
            f"gripper action must be `open`, `close`, or explicit `width_m`; got {action!r}",
        )

    def dispatch(self, execution_id: str) -> None:
        """Start the background motion worker for an accepted execution."""
        with self._lock:
            record = self._executions.get(execution_id)
            if record is None:
                raise IntegrationError(f"unknown execution_id `{execution_id}`")
            if record.state != "ACCEPTED" or record.worker is not None:
                return
            worker = threading.Thread(
                target=self._run_worker,
                args=(execution_id,),
                name=f"piper-exec-{execution_id[-6:]}",
                daemon=True,
            )
            record.worker = worker
            worker.start()

    def _update_record(
        self,
        record: ExecutionRecord,
        *,
        state: str | None = None,
        detail: str | None = None,
        stage_epoch: int | None = None,
        completed_units: int | None = None,
        clear_active: bool = False,
        mark_safe_settled: bool = False,
    ) -> None:
        now_ns = time.monotonic_ns()
        with self._lock:
            if state is not None:
                record.state = state
            if detail is not None:
                record.detail = detail
            if stage_epoch is not None:
                record.stage_epoch = stage_epoch
            if completed_units is not None:
                record.completed_units = completed_units
            record.updated_at_ns = now_ns
            if mark_safe_settled:
                record.safe_stop_settled_at_ns = now_ns
                self._last_safe_state_ns = now_ns
            if clear_active and self._active_execution_id == record.execution_id:
                self._active_execution_id = None

    def _run_worker(self, execution_id: str) -> None:
        with self._lock:
            record = self._executions[execution_id]
            if record.cancel_requested or record.cancel_event.is_set():
                snap = self.backend.hold_stop()
                self._update_record(
                    record,
                    state="CANCELLED",
                    detail=f"cancelled before motion started ({snap.control_mode})",
                    clear_active=True,
                    mark_safe_settled=self._is_snapshot_safe_stopped(snap),
                )
                return
            record.state = "RUNNING"
            record.stage_epoch = 1
            record.completed_units = 0
            record.detail = f"executing {record.operation}"
            record.updated_at_ns = time.monotonic_ns()

        try:
            speed = self.safety_guard.validate_speed(record.parameters.get("speed_percent"))

            if record.operation == "manipulation.pick_object@v1":
                # Defer ensure_enabled() until AFTER vision localization & full trajectory validation.
                self._exec_pick_object(record, speed)
            else:
                self.backend.ensure_enabled()
                if record.operation == "manipulation.home@v1":
                    self._exec_home(record, speed)
                elif record.operation == "manipulation.move_joint@v1":
                    self._exec_move_joint(record, speed)
                elif record.operation == "manipulation.gripper@v1":
                    self._exec_gripper(record)
                elif record.operation == "manipulation.pick_and_place@v1":
                    self._exec_pick_and_place(record, speed)
                elif record.operation == "manipulation.move_cartesian@v1":
                    self._exec_move_cartesian(record, speed)
                else:
                    raise SafetyViolationError("UNSUPPORTED_OPERATION", record.operation)
        except (SafetyViolationError, VisionError) as exc:
            snap = self.backend.hold_stop()
            self._update_record(
                record,
                state="FAILED",
                detail=str(exc),
                clear_active=True,
                mark_safe_settled=self._is_snapshot_safe_stopped(snap),
            )
        except Exception as exc:  # noqa: BLE001
            LOG.exception("PiPER execution %s failed unexpectedly", execution_id)
            snap = self.backend.hold_stop()
            self._update_record(
                record,
                state="FAILED",
                detail=f"execution error (arm held): {exc}",
                clear_active=True,
                mark_safe_settled=self._is_snapshot_safe_stopped(snap),
            )

    def _finish_step_outcome(self, record: ExecutionRecord, *, cancelled: bool, faulted: bool, detail: str) -> bool:
        """Handle cancellation or hardware fault after a motion primitive. Returns True if terminal."""
        if cancelled or record.cancel_event.is_set():
            snap = self.backend.hold_stop()
            self._update_record(
                record,
                state="CANCELLED",
                detail=f"{detail} | {snap.detail}",
                clear_active=True,
                mark_safe_settled=self._is_snapshot_safe_stopped(snap),
            )
            return True
        if faulted:
            snap = self.backend.hold_stop()
            self._update_record(
                record,
                state="FAILED",
                detail=f"{detail} | {snap.detail}",
                clear_active=True,
                mark_safe_settled=self._is_snapshot_safe_stopped(snap),
            )
            return True
        return False

    def _exec_home(self, record: ExecutionRecord, speed: int) -> None:
        pose_name = str(record.parameters.get("pose", "home")).strip()
        pose = self.poses.get(pose_name)
        snap = self.backend.read_state()
        target, _ = self.safety_guard.validate_trajectory_segment(snap.joints_rad, pose.joints_rad)
        res = self.backend.move_joints(
            target,
            speed,
            record.cancel_event,
            progress_cb=lambda pct: self._update_record(record, completed_units=pct),
        )
        if self._finish_step_outcome(record, cancelled=res.cancelled, faulted=res.faulted, detail=res.detail):
            return

        set_gripper = _parse_optional_bool(record.parameters.get("set_gripper"), default=True)
        if set_gripper and pose.gripper_width_m is not None:
            w, eff = self.safety_guard.validate_gripper(pose.gripper_width_m)
            self._update_record(record, stage_epoch=2, detail=f"setting gripper for `{pose_name}`")
            gres = self.backend.move_gripper(w, eff, record.cancel_event)
            if self._finish_step_outcome(record, cancelled=gres.cancelled, faulted=gres.faulted, detail=gres.detail):
                return

        self._update_record(
            record,
            state="COMPLETED",
            detail=f"reached `{pose_name}` pose at {speed}% speed",
            completed_units=100,
            clear_active=True,
        )

    def _exec_move_joint(self, record: ExecutionRecord, speed: int) -> None:
        target = _parse_joint_vector(record.parameters, self.poses)
        snap = self.backend.read_state()
        validated, _ = self.safety_guard.validate_trajectory_segment(snap.joints_rad, target)
        res = self.backend.move_joints(
            validated,
            speed,
            record.cancel_event,
            progress_cb=lambda pct: self._update_record(record, completed_units=pct),
        )
        if self._finish_step_outcome(record, cancelled=res.cancelled, faulted=res.faulted, detail=res.detail):
            return
        self._update_record(
            record,
            state="COMPLETED",
            detail=f"joint move completed at {speed}% speed",
            completed_units=100,
            clear_active=True,
        )

    def _exec_gripper(self, record: ExecutionRecord) -> None:
        width_raw, effort_raw = self._resolve_gripper_params(record.parameters)
        w, eff = self.safety_guard.validate_gripper(width_raw, effort_raw)
        res = self.backend.move_gripper(w, eff, record.cancel_event)
        if self._finish_step_outcome(record, cancelled=res.cancelled, faulted=res.faulted, detail=res.detail):
            return
        self._update_record(
            record,
            state="COMPLETED",
            detail=f"gripper set to width={w:.4f} m, effort={eff:.2f} Nm",
            completed_units=100,
            clear_active=True,
        )

    def _exec_pick_and_place(self, record: ExecutionRecord, speed: int) -> None:
        p = record.parameters
        pick_above = self.poses.get(str(p.get("pick_above_pose", "pick_above")))
        pick = self.poses.get(str(p.get("pick_pose", "pick")))
        place_above = self.poses.get(str(p.get("place_above_pose", "place_above")))
        place = self.poses.get(str(p.get("place_pose", "place")))
        ret = self.poses.get(str(p.get("return_pose", "home")))

        open_w, eff = self.safety_guard.validate_gripper(
            float(p.get("open_width_m", 0.060)),
            float(p.get("effort_nm", 0.8)),
        )
        grasp_w, _ = self.safety_guard.validate_gripper(
            float(p.get("grasp_width_m", 0.015)),
            eff,
        )

        stages: list[tuple[str, str, Any]] = [
            ("open_gripper_pre_pick", "gripper", (open_w, eff)),
            ("move_pick_above", "joints", pick_above.joints_rad),
            ("move_pick", "joints", pick.joints_rad),
            ("close_gripper_grasp", "gripper", (grasp_w, eff)),
            ("lift_pick_above", "joints", pick_above.joints_rad),
            ("move_place_above", "joints", place_above.joints_rad),
            ("move_place", "joints", place.joints_rad),
            ("open_gripper_release", "gripper", (open_w, eff)),
            ("retract_place_above", "joints", place_above.joints_rad),
            ("return_pose", "joints", ret.joints_rad),
        ]

        total = len(stages)
        for idx, (label, kind, payload) in enumerate(stages, start=1):
            self._update_record(
                record,
                stage_epoch=idx,
                completed_units=int(((idx - 1) / total) * 100),
                detail=f"pick_and_place stage {idx}/{total}: {label}",
            )
            if kind == "gripper":
                w, e = payload
                res = self.backend.move_gripper(w, e, record.cancel_event)
            else:
                snap = self.backend.read_state()
                validated, _ = self.safety_guard.validate_trajectory_segment(snap.joints_rad, payload)
                res = self.backend.move_joints(validated, speed, record.cancel_event)
            if self._finish_step_outcome(record, cancelled=res.cancelled, faulted=res.faulted, detail=f"{label}: {res.detail}"):
                return

        self._update_record(
            record,
            state="COMPLETED",
            detail=f"pick_and_place completed ({total} stages at {speed}% speed)",
            completed_units=100,
            clear_active=True,
        )

    def _exec_move_cartesian(self, record: ExecutionRecord, speed: int) -> None:
        p = record.parameters
        x = _parse_finite_float(p, "x", required=True)
        y = _parse_finite_float(p, "y", required=True)
        z = _parse_finite_float(p, "z", required=True)
        assert x is not None and y is not None and z is not None
        yaw_rad = _parse_finite_float(p, "yaw_rad", default=0.0) or 0.0
        max_tilt = _parse_finite_float(p, "max_radial_tilt_deg", default=35.0) or 35.0

        snap = self.backend.read_state()
        sol, eff_yaw, tilt_deg = solve_top_down_ik(
            self.kinematics,
            self.safety_guard,
            (x, y, z),
            grasp_yaw_rad=yaw_rad,
            reference_joints=snap.joints_rad,
            max_radial_tilt_deg=max_tilt,
        )
        validated, _ = self.safety_guard.validate_trajectory_segment(snap.joints_rad, sol.joints_rad)
        self._update_record(
            record,
            stage_epoch=1,
            detail=(
                f"moving Cartesian to ({x:.3f}, {y:.3f}, {z:.3f}) m "
                f"(yaw={eff_yaw:.2f} rad, tilt={tilt_deg:.0f} deg, ik_err={sol.position_error_m * 1000.0:.2f} mm)"
            ),
        )
        res = self.backend.move_joints(
            validated,
            speed,
            record.cancel_event,
            progress_cb=lambda pct: self._update_record(record, completed_units=pct),
        )
        if self._finish_step_outcome(record, cancelled=res.cancelled, faulted=res.faulted, detail=res.detail):
            return
        self._update_record(
            record,
            state="COMPLETED",
            detail=(
                f"reached ({x:.3f}, {y:.3f}, {z:.3f}) m at {speed}% speed "
                f"(ik_err={sol.position_error_m * 1000.0:.2f} mm)"
            ),
            completed_units=100,
            clear_active=True,
        )

    def _exec_pick_object(self, record: ExecutionRecord, speed: int) -> None:
        p = record.parameters
        approach_h = _parse_finite_float(p, "approach_height_m", default=0.09) or 0.09
        z_offset = _parse_finite_float(p, "z_offset_m", default=0.0) or 0.0
        max_tilt = _parse_finite_float(p, "max_radial_tilt_deg", default=35.0) or 35.0
        default_open = min(0.080, self.safety_guard.config.gripper_max_m)
        open_w, eff = self.safety_guard.validate_gripper(
            _parse_finite_float(p, "open_width_m", default=default_open) or default_open,
            _parse_finite_float(p, "effort_nm", default=0.8),
        )
        explicit_grasp_w = _parse_finite_float(p, "grasp_width_m", default=None)
        skip_place = _parse_optional_bool(p.get("skip_place"), default=False)
        ret = self.poses.get(str(p.get("return_pose", "home")))

        if record.cancel_event.is_set():
            self._finish_step_outcome(record, cancelled=True, faulted=False, detail="cancelled before localization")
            return

        # Stage 1: Vision localization (or explicit base_link coordinates)
        target_obj_raw = p.get("target_object")
        estimated_w: float | None = None
        if isinstance(target_obj_raw, str) and target_obj_raw.strip():
            target_label = target_obj_raw.strip()
            self._update_record(
                record,
                stage_epoch=1,
                completed_units=5,
                detail=f"pick_object: localizing `{target_label}` via RGB-D camera",
            )
            if self.vision is None or not self.vision.is_ready():
                raise VisionError(self._vision_error or "vision pipeline is offline")
            loc = self.vision.localize(
                target_label,
                safety_guard=self.safety_guard,
                z_offset_m=z_offset,
            )
            with self._lock:
                self._last_vision_localization = loc.as_dict()
            pick_xyz = loc.p_base_m
            pick_yaw = _parse_finite_float(p, "yaw_rad", default=None)
            if pick_yaw is None:
                pick_yaw = loc.grasp_yaw_rad
            estimated_w = loc.estimated_width_m
        else:
            x = _parse_finite_float(p, "x", required=True)
            y = _parse_finite_float(p, "y", required=True)
            z = _parse_finite_float(p, "z", required=True)
            assert x is not None and y is not None and z is not None
            target_label = f"({x:.3f},{y:.3f},{z + z_offset:.3f})"
            pick_xyz = (x, y, z + z_offset)
            pick_yaw = _parse_finite_float(p, "yaw_rad", default=0.0) or 0.0

        if record.cancel_event.is_set():
            self._finish_step_outcome(record, cancelled=True, faulted=False, detail="cancelled after localization")
            return

        # Compute gripper pinch width
        if explicit_grasp_w is not None:
            grasp_w, _ = self.safety_guard.validate_gripper(explicit_grasp_w, eff)
        elif estimated_w is not None:
            auto_w = max(
                self.safety_guard.config.gripper_min_m + 0.005,
                min(open_w - 0.010, estimated_w - 0.012),
            )
            auto_w = min(auto_w, self.safety_guard.config.gripper_max_m)
            grasp_w, _ = self.safety_guard.validate_gripper(auto_w, eff)
        else:
            grasp_w, _ = self.safety_guard.validate_gripper(0.015, eff)

        # Stage 2: Solve pick + place IK and pre-validate EVERY segment BEFORE moving motors!
        snap = self.backend.read_state()
        self._update_record(
            record,
            stage_epoch=2,
            completed_units=10,
            detail=f"pick_object: solving top-down IK for `{target_label}` at ({pick_xyz[0]:.3f}, {pick_xyz[1]:.3f}, {pick_xyz[2]:.3f}) m",
        )
        pick_plan = plan_top_down_grasp(
            self.kinematics,
            self.safety_guard,
            pick_xyz,
            grasp_yaw_rad=pick_yaw,
            approach_height_m=approach_h,
            start_joints=snap.joints_rad,
            max_radial_tilt_deg=max_tilt,
        )

        place_above_j: tuple[float, ...] | None = None
        place_j: tuple[float, ...] | None = None
        if not skip_place:
            place_target_raw = p.get("place_target")
            has_place_xyz = any(k in p and p[k] is not None for k in ("place_x", "place_y", "place_z"))
            if isinstance(place_target_raw, str) and place_target_raw.strip():
                if self.vision is None or not self.vision.is_ready():
                    raise VisionError("place_target requires an online vision pipeline")
                place_z_off = _parse_finite_float(p, "place_z_offset_m", default=0.04) or 0.04
                # Localize without safety_guard first so out-of-reach targets (e.g. robot dog parked
                # slightly outside reach) still fail closed WITH actionable carrier repositioning deltas.
                ploc = self.vision.localize(
                    place_target_raw.strip(),
                    safety_guard=None,
                    z_offset_m=place_z_off,
                )
                px, py, pz = ploc.p_base_m
                corr = self.safety_guard.compute_drop_zone_correction(px, py, pz)
                if self.safety_guard.config.drop_zone is not None and py >= 0.30 and not corr.get("in_drop_zone", False):
                    raise SafetyViolationError(
                        "PLACE_TARGET_OUT_OF_REACH",
                        f"place_target `{place_target_raw.strip()}` at ({px:+.3f}, {py:+.3f}, {pz:+.3f})m "
                        f"is unreachable: {corr['hint']}",
                    )
                try:
                    pplan = plan_top_down_grasp(
                        self.kinematics,
                        self.safety_guard,
                        ploc.p_base_m,
                        grasp_yaw_rad=ploc.grasp_yaw_rad,
                        approach_height_m=approach_h,
                        start_joints=pick_plan.pre_grasp.joints_rad,
                        max_radial_tilt_deg=max_tilt,
                    )
                except SafetyViolationError as exc:
                    if py >= 0.30 and not corr.get("in_drop_zone", True):
                        raise SafetyViolationError(exc.code, f"{exc.message} | {corr['hint']}") from exc
                    raise
                place_above_j = pplan.pre_grasp.joints_rad
                place_j = pplan.grasp.joints_rad
            elif has_place_xyz:
                px = _parse_finite_float(p, "place_x", required=True)
                py = _parse_finite_float(p, "place_y", required=True)
                pz = _parse_finite_float(p, "place_z", required=True)
                assert px is not None and py is not None and pz is not None
                pplan = plan_top_down_grasp(
                    self.kinematics,
                    self.safety_guard,
                    (px, py, pz),
                    grasp_yaw_rad=_parse_finite_float(p, "place_yaw_rad", default=0.0) or 0.0,
                    approach_height_m=approach_h,
                    start_joints=pick_plan.pre_grasp.joints_rad,
                    max_radial_tilt_deg=max_tilt,
                )
                place_above_j = pplan.pre_grasp.joints_rad
                place_j = pplan.grasp.joints_rad
            else:
                place_above_j = self.poses.get(str(p.get("place_above_pose", "place_above"))).joints_rad
                place_j = self.poses.get(str(p.get("place_pose", "place"))).joints_rad

        stages: list[tuple[str, str, Any]] = [
            ("open_gripper_pre_pick", "gripper", (open_w, eff)),
            ("move_pick_pre_grasp", "joints", pick_plan.pre_grasp.joints_rad),
            ("move_pick_grasp", "joints", pick_plan.grasp.joints_rad),
            ("close_gripper_grasp", "gripper", (grasp_w, eff)),
            ("lift_pick_pre_grasp", "joints", pick_plan.pre_grasp.joints_rad),
        ]
        if place_above_j is not None and place_j is not None:
            stages.extend(
                [
                    ("move_place_above", "joints", place_above_j),
                    ("move_place", "joints", place_j),
                    ("open_gripper_release", "gripper", (open_w, eff)),
                    ("retract_place_above", "joints", place_above_j),
                ]
            )
        stages.append(("return_pose", "joints", ret.joints_rad))

        # Fail-closed full trajectory validation BEFORE enabling/commanding any motor
        prev_j = snap.joints_rad
        for _, kind, payload in stages:
            if kind == "joints":
                self.safety_guard.validate_trajectory_segment(prev_j, payload)
                prev_j = payload

        if record.cancel_event.is_set():
            self._finish_step_outcome(record, cancelled=True, faulted=False, detail="cancelled before motion")
            return

        self.backend.ensure_enabled()

        total = len(stages)
        for idx, (label, kind, payload) in enumerate(stages, start=1):
            self._update_record(
                record,
                stage_epoch=idx + 2,
                completed_units=15 + int(((idx - 1) / total) * 85),
                detail=f"pick_object `{target_label}` stage {idx}/{total}: {label}",
            )
            if kind == "gripper":
                w, e = payload
                res = self.backend.move_gripper(w, e, record.cancel_event)
            else:
                cur = self.backend.read_state()
                validated, _ = self.safety_guard.validate_trajectory_segment(cur.joints_rad, payload)
                res = self.backend.move_joints(validated, speed, record.cancel_event)
            if self._finish_step_outcome(
                record,
                cancelled=res.cancelled,
                faulted=res.faulted,
                detail=f"{label}: {res.detail}",
            ):
                return

        self._update_record(
            record,
            state="COMPLETED",
            detail=(
                f"pick_object `{target_label}` completed at ({pick_xyz[0]:.3f}, {pick_xyz[1]:.3f}, {pick_xyz[2]:.3f}) m "
                f"(ik_err={pick_plan.grasp.position_error_m * 1000.0:.2f} mm, {total} stages at {speed}% speed)"
            ),
            completed_units=100,
            clear_active=True,
        )

    def status(self, request: object) -> dict[str, object]:
        """Serve ``POST /v1/executions/status``."""
        if not isinstance(request, dict) or not isinstance(request.get("execution_id"), str):
            raise IntegrationError("status requires `execution_id` string")
        execution_id = request["execution_id"]
        with self._lock:
            record = self._executions.get(execution_id)
            if record is None:
                raise IntegrationError(f"unknown execution_id `{execution_id}`")
            return {
                "execution_id": record.execution_id,
                "attempt_id": record.attempt_id,
                "operation": record.operation,
                "state": record.state,
                "detail": record.detail,
            }

    def cancel(self, request: object) -> dict[str, object]:
        """Serve ``POST /v1/executions/cancel`` with active HOLD (NEVER DisableArm)."""
        if not isinstance(request, dict) or not isinstance(request.get("execution_id"), str):
            raise IntegrationError("cancel requires `execution_id` string")
        execution_id = request["execution_id"]
        with self._lock:
            record = self._executions.get(execution_id)
            if record is None:
                raise IntegrationError(f"unknown execution_id `{execution_id}`")
            record.cancel_requested = True
            record.cancel_event.set()
            worker = record.worker

        # Immediately enforce position-hold (never DisableArm) even if worker is mid-tick.
        snap = self.backend.hold_stop()
        if worker is not None and worker.is_alive():
            worker.join(timeout=5.0)

        with self._lock:
            record = self._executions[execution_id]
            if record.state not in TERMINAL_STATES:
                self._update_record(
                    record,
                    state="CANCELLED",
                    detail=f"cancelled via active HOLD ({snap.detail})",
                    clear_active=True,
                    mark_safe_settled=self._is_snapshot_safe_stopped(snap),
                )
            elif record.state == "CANCELLED" and record.safe_stop_settled_at_ns is None:
                if self._is_snapshot_safe_stopped(snap):
                    self._update_record(record, mark_safe_settled=True)
            return {
                "execution_id": record.execution_id,
                "state": record.state,
                "detail": record.detail,
                "held_without_disable": snap.enabled and snap.holding,
            }

    def safe_park_and_disable(self, *, park_first: bool = True, speed_percent: int | None = None) -> dict[str, object]:
        """Explicit operator-only flow: slowly park at ``rest`` then allow ``DisableArm``."""
        with self._lock:
            if self._active_execution_id is not None:
                active = self._executions.get(self._active_execution_id)
                if active is not None and active.state not in TERMINAL_STATES:
                    raise IntegrationError(
                        f"cannot safe-disable while execution `{active.execution_id}` is active; cancel first"
                    )

        rest_pose = self.poses.get("rest")
        safe_speed = self.safety_guard.validate_speed(
            speed_percent if speed_percent is not None else min(10, self.safety_guard.config.max_speed_percent)
        )
        if park_first:
            snap = self.backend.read_state()
            validated, _ = self.safety_guard.validate_trajectory_segment(snap.joints_rad, rest_pose.joints_rad)
            self.backend.ensure_enabled()
            res = self.backend.move_joints(validated, safe_speed, threading.Event())
            if not res.reached:
                self.backend.hold_stop()
                raise SafetyViolationError(
                    "SAFE_PARK_FAILED",
                    f"failed to reach rest pose before disable ({res.detail}); arm remains held",
                )
            self.backend.hold_stop()

        snap = self.backend.read_state()
        self.safety_guard.verify_safe_to_disable(
            snap.joints_rad,
            snap.joint_velocities_rad_s,
            rest_pose.joints_rad,
            explicit_request=True,
        )
        final_snap = self.backend.safe_disable_at_rest()
        return {
            "disabled": not final_snap.enabled,
            "control_mode": final_snap.control_mode,
            "detail": final_snap.detail,
            "joints_rad": [round(v, 5) for v in final_snap.joints_rad],
        }

    def progress(self) -> dict[str, object]:
        """Serve ``GET /v1/executions/progress`` (``roboguide.execution-progress/v0.1``)."""
        with self._lock:
            if self._active_execution_id is None:
                return {"schema_version": PROGRESS_SCHEMA, "executions": []}
            record = self._executions.get(self._active_execution_id)
            if record is None or record.state in TERMINAL_STATES:
                return {"schema_version": PROGRESS_SCHEMA, "executions": []}
            if record.state == "ACCEPTED":
                sample = {
                    "execution_id": record.attempt_id,
                    "operation": _split_operation_ref(record.operation),
                    "stage_epoch": 0,
                    "completed_units": None,
                    "activity": "waiting",
                }
            else:
                sample = {
                    "execution_id": record.attempt_id,
                    "operation": _split_operation_ref(record.operation),
                    "stage_epoch": max(1, record.stage_epoch),
                    "completed_units": record.completed_units if record.completed_units is not None else 0,
                    "activity": "working",
                }
            return {"schema_version": PROGRESS_SCHEMA, "executions": [sample]}

    def safe_state_observations(self) -> dict[str, object]:
        """Serve ``GET /v1/executions/safe-state`` (``roboguide.safe-state-observation/v0.2``).

        Emits attempt-bound ``device-observation`` evidence ONLY when the live
        hardware snapshot confirms stationary safe posture (velocity <= eps and
        actively holding or safely disabled at rest).
        """
        snap = self.backend.read_state()
        if not self._is_snapshot_safe_stopped(snap):
            return {"observations": []}

        observations: list[dict[str, object]] = []
        with self._lock:
            records = sorted(
                self._executions.values(),
                key=lambda r: r.updated_at_ns,
                reverse=True,
            )[:256]

            for rec in records:
                if rec.execution_generation is None or rec.safe_stop_settled_at_ns is None:
                    continue
                if snap.observed_at_monotonic_ns < rec.safe_stop_settled_at_ns:
                    continue

                if rec.state == "CANCELLED" and rec.cancel_requested:
                    # Exact v0.2 shape required by integration-server safety_stop.rs
                    observations.append(
                        {
                            "execution_id": rec.attempt_id,
                            "execution_generation": rec.execution_generation,
                            "command_id": f"cancel-{rec.attempt_id}",
                            "safe_state": True,
                            "assurance": "device-observation",
                        }
                    )
                elif rec.state == "FAILED" and not rec.cancel_requested:
                    # Exact natural device failure shape required by safety_stop.rs
                    observations.append(
                        {
                            "execution_id": rec.attempt_id,
                            "execution_generation": rec.execution_generation,
                            "command_id": None,
                            "terminal_state": "FAILED",
                            "safe_state": True,
                            "assurance": "device-observation",
                        }
                    )

        return {"observations": observations}
