"""Unit tests for PiperAdapter execution state machine, cancel-hold safety, and readiness."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from piper_arm_adapter.adapter import IntegrationError, PiperAdapter
from piper_workbench.backends import MockPiperBackend, RobonixPiperBackend
from piper_workbench.poses import PoseLibrary
from piper_workbench.safety import SafetyConfig, SafetyGuard, SafetyViolationError

ADAPTER_ROOT = Path(__file__).resolve().parent.parent
POSES_YAML = ADAPTER_ROOT / "poses.yaml"


def _make_adapter(*, full_speed_rad_s: float = 4.0) -> tuple[PiperAdapter, MockPiperBackend]:
    cfg = SafetyConfig(
        default_speed_percent=15,
        max_speed_percent=20,
        stop_settle_duration_s=0.05,
    )
    guard = SafetyGuard(config=cfg)
    poses = PoseLibrary.from_yaml(POSES_YAML, guard)
    backend = MockPiperBackend(
        initial_joints_rad=poses.get("rest").joints_rad,
        initial_gripper_width_m=0.005,
        safety_config=cfg,
        tick_s=0.01,
        full_speed_rad_s=full_speed_rad_s,
    )
    adapter = PiperAdapter(backend=backend, safety_guard=guard, poses=poses, node_id="piper-arm-test")
    adapter.start()
    return adapter, backend


def _wait_terminal(adapter: PiperAdapter, execution_id: str, timeout_s: float = 10.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st = adapter.status({"execution_id": execution_id})
        if st["state"] in {"COMPLETED", "FAILED", "CANCELLED"}:
            return st
        time.sleep(0.02)
    raise AssertionError(f"execution {execution_id} did not reach terminal state in {timeout_s}s")


def test_sequential_operations_lifecycle() -> None:
    adapter, backend = _make_adapter(full_speed_rad_s=10.0)
    try:
        assert adapter.health()["state"] == "ONLINE"
        assert adapter.readiness("manipulation.home@v1")["state"] == "READY"
        assert adapter.readiness("manipulation.pick_and_place@v1")["state"] == "READY"

        # 1. Home
        r1 = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.home@v1",
                    "attempt_id": "att-1",
                    "execution_generation": 1,
                    "parameters": {"pose": "home", "speed_percent": 15},
                }
            }
        )
        assert r1["state"] == "ACCEPTED"
        assert r1["rejected"] is False
        adapter.dispatch(str(r1["execution_id"]))
        st1 = _wait_terminal(adapter, str(r1["execution_id"]))
        assert st1["state"] == "COMPLETED"
        assert backend.last_commanded_speed_percent == 15

        # 2. Move joint via scalar j1..j6 parameters (RoboGuide scalar profile)
        r2 = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.move_joint@v1",
                    "attempt_id": "att-2",
                    "execution_generation": 1,
                    "parameters": {
                        "j1": 0.0,
                        "j2": 1.15,
                        "j3": -1.05,
                        "j4": 0.0,
                        "j5": 0.55,
                        "j6": 0.0,
                        "speed_percent": 20,
                    },
                }
            }
        )
        adapter.dispatch(str(r2["execution_id"]))
        st2 = _wait_terminal(adapter, str(r2["execution_id"]))
        assert st2["state"] == "COMPLETED"

        # 3. Gripper control
        r3 = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.gripper@v1",
                    "attempt_id": "att-3",
                    "execution_generation": 1,
                    "parameters": {"action": "open", "effort_nm": 0.7},
                }
            }
        )
        adapter.dispatch(str(r3["execution_id"]))
        st3 = _wait_terminal(adapter, str(r3["execution_id"]))
        assert st3["state"] == "COMPLETED"
        assert backend.read_state().gripper_width_m == pytest.approx(0.065, abs=1e-3)

        # 4. Pick and place
        r4 = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.pick_and_place@v1",
                    "attempt_id": "att-4",
                    "execution_generation": 1,
                    "parameters": {"speed_percent": 20},
                }
            }
        )
        adapter.dispatch(str(r4["execution_id"]))
        st4 = _wait_terminal(adapter, str(r4["execution_id"]))
        assert st4["state"] == "COMPLETED"
        assert backend.disable_arm_calls == 0
    finally:
        adapter.stop()


def test_cancel_mid_motion_holds_torque_and_never_disables_arm() -> None:
    # Slow speed so we reliably intercept mid-motion
    adapter, backend = _make_adapter(full_speed_rad_s=1.0)
    try:
        resp = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.pick_and_place@v1",
                    "attempt_id": "att-cancel-01",
                    "execution_generation": 2,
                    "parameters": {"speed_percent": 5},
                }
            }
        )
        exec_id = str(resp["execution_id"])
        adapter.dispatch(exec_id)

        # Wait until RUNNING
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if adapter.status({"execution_id": exec_id})["state"] == "RUNNING":
                break
            time.sleep(0.01)
        assert adapter.status({"execution_id": exec_id})["state"] == "RUNNING"
        time.sleep(0.08)

        cancel_resp = adapter.cancel({"execution_id": exec_id})
        assert cancel_resp["state"] == "CANCELLED"
        assert cancel_resp["held_without_disable"] is True

        # HARD SAFETY RED LINE: DisableArm must NEVER have been called!
        assert backend.disable_arm_calls == 0
        assert backend.hold_stop_calls >= 1

        snap = backend.read_state()
        assert snap.enabled is True
        assert snap.holding is True
        assert snap.moving is False
        assert snap.max_joint_speed_rad_s <= adapter.safety_guard.config.stop_velocity_eps_rad_s

        # Verify exact roboguide.safe-state-observation/v0.2 evidence
        safe_obs = adapter.safe_state_observations()
        observations = safe_obs["observations"]
        assert isinstance(observations, list) and len(observations) == 1
        obs = observations[0]
        assert obs == {
            "execution_id": "att-cancel-01",
            "execution_generation": 2,
            "command_id": "cancel-att-cancel-01",
            "safe_state": True,
            "assurance": "device-observation",
        }
    finally:
        adapter.stop()


def test_out_of_bounds_rejected_fail_closed_with_zero_motion() -> None:
    adapter, backend = _make_adapter()
    try:
        before_joints = backend.read_state().joints_rad
        resp = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.move_joint@v1",
                    "attempt_id": "att-oob-1",
                    "execution_generation": 1,
                    "parameters": {
                        "j1": 0.0,
                        "j2": 2.7,
                        "j3": -0.3,
                        "j4": 0.0,
                        "j5": 0.5,
                        "j6": 0.0,
                        "speed_percent": 15,
                    },
                }
            }
        )
        assert resp["state"] == "FAILED"
        assert resp["rejected"] is True
        assert "TABLE_Z_MIN_VIOLATION" in str(resp["detail"])

        # Dispatching a rejected handle is a no-op and leaves arm untouched
        adapter.dispatch(str(resp["execution_id"]))
        assert backend.read_state().joints_rad == before_joints
        assert adapter.status({"execution_id": str(resp["execution_id"])})["state"] == "FAILED"

        # Speed limit > 20% also fails closed
        resp2 = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.home@v1",
                    "attempt_id": "att-oob-speed",
                    "execution_generation": 1,
                    "parameters": {"pose": "home", "speed_percent": 80},
                }
            }
        )
        assert resp2["state"] == "FAILED"
        assert "SPEED_LIMIT_EXCEEDED" in str(resp2["detail"])
    finally:
        adapter.stop()


def test_idempotent_attempt_and_busy_lock() -> None:
    adapter, _ = _make_adapter(full_speed_rad_s=1.0)
    try:
        req = {
            "invocation": {
                "operation": "manipulation.home@v1",
                "attempt_id": "att-dup",
                "execution_generation": 1,
                "parameters": {"pose": "home", "speed_percent": 5},
            }
        }
        first = adapter.accept(req)
        second = adapter.accept(req)
        assert first["execution_id"] == second["execution_id"]

        # Overlapping distinct attempt rejected while arm holds active lock
        with pytest.raises(IntegrationError, match="arm is busy"):
            adapter.accept(
                {
                    "invocation": {
                        "operation": "manipulation.gripper@v1",
                        "attempt_id": "att-concurrent",
                        "execution_generation": 1,
                        "parameters": {"action": "open"},
                    }
                }
            )
    finally:
        adapter.stop()


def test_fault_degrades_health_and_blocks_readiness() -> None:
    adapter, backend = _make_adapter()
    try:
        backend.inject_fault("joint3", 4)
        assert adapter.health()["state"] == "DEGRADED"
        assert adapter.readiness("manipulation.home@v1")["state"] == "UNAVAILABLE"

        backend.clear_faults()
        assert adapter.health()["state"] == "ONLINE"
        assert adapter.readiness("manipulation.home@v1")["state"] == "READY"
    finally:
        adapter.stop()


def test_safe_park_and_disable_only_after_rest() -> None:
    adapter, backend = _make_adapter(full_speed_rad_s=10.0)
    try:
        # Move away to home first
        r = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.home@v1",
                    "attempt_id": "att-move-home",
                    "execution_generation": 1,
                    "parameters": {"pose": "home", "speed_percent": 20},
                }
            }
        )
        adapter.dispatch(str(r["execution_id"]))
        assert _wait_terminal(adapter, str(r["execution_id"]))["state"] == "COMPLETED"

        # Trying to disable without parking first must fail closed!
        with pytest.raises(SafetyViolationError) as exc_info:
            adapter.safe_park_and_disable(park_first=False)
        assert exc_info.value.code == "ARM_NOT_AT_REST_POSE"
        assert backend.disable_arm_calls == 0

        # Explicit park_first=True parks at rest then disables cleanly
        res = adapter.safe_park_and_disable(park_first=True, speed_percent=15)
        assert res["disabled"] is True
        assert backend.disable_arm_calls == 1
        assert backend.read_state().enabled is False
    finally:
        adapter.stop()


def test_robonix_backend_fails_closed_when_unreachable() -> None:
    cfg = SafetyConfig()
    guard = SafetyGuard(config=cfg)
    poses = PoseLibrary.from_yaml(POSES_YAML, guard)
    backend = RobonixPiperBackend(endpoint="http://127.0.0.1:1", timeout_s=0.2, safety_config=cfg)
    adapter = PiperAdapter(backend=backend, safety_guard=guard, poses=poses)
    adapter.start()
    try:
        assert adapter.health()["state"] == "OFFLINE"
        assert adapter.readiness("manipulation.home@v1")["state"] == "UNAVAILABLE"
    finally:
        adapter.stop()
