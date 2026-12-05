"""Unit & integration tests for thin RoboGuide adapter integration with piper-workbench IK, vision, preview & drop-zone hints."""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from piper_workbench.backends import MockPiperBackend
from piper_workbench.ik import plan_top_down_grasp, solve_top_down_ik
from piper_workbench.kinematics import PiperKinematics
from piper_workbench.poses import PoseLibrary
from piper_workbench.preview_server import PiperPreviewServer
from piper_workbench.safety import DropZoneConfig, SafetyConfig, SafetyGuard, SafetyViolationError
from piper_workbench.vision import (
    ColorBlobDetector,
    CompositeDetector,
    HandEyeCalibration,
    MockObjectDetector,
    MockRgbdCamera,
    VisionError,
    VisionGraspPipeline,
    default_mock_hand_eye,
    solve_rigid_transform_kabsch,
)

from piper_arm_adapter.__main__ import _build_vision_pipeline, build_parser
from piper_arm_adapter.adapter import PiperAdapter
from piper_arm_adapter.http_service import PiperHttpServer

ADAPTER_ROOT = Path(__file__).resolve().parent.parent
POSES_YAML = ADAPTER_ROOT / "poses.yaml"


def _http_json(url: str, method: str = "GET", payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:  # noqa: S310
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _make_vision_adapter(*, full_speed_rad_s: float = 12.0) -> tuple[PiperAdapter, MockPiperBackend]:
    cfg = SafetyConfig(gripper_max_m=0.095, stop_settle_duration_s=0.05)
    guard = SafetyGuard(config=cfg)
    poses = PoseLibrary.from_yaml(POSES_YAML, guard)
    backend = MockPiperBackend(
        initial_joints_rad=poses.get("rest").joints_rad,
        safety_config=cfg,
        full_speed_rad_s=full_speed_rad_s,
    )
    hand_eye = default_mock_hand_eye()
    cam = MockRgbdCamera(hand_eye=hand_eye)
    pipeline = VisionGraspPipeline(
        camera=cam,
        detector=CompositeDetector(MockObjectDetector(cam)),
        hand_eye=hand_eye,
    )
    adapter = PiperAdapter(backend=backend, safety_guard=guard, poses=poses, vision=pipeline)
    adapter.start()
    return adapter, backend


def _wait_exec_terminal(adapter: PiperAdapter, exec_id: str, timeout_s: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st = adapter.status({"execution_id": exec_id})
        if st["state"] in {"COMPLETED", "FAILED", "CANCELLED"}:
            return st
        time.sleep(0.02)
    raise TimeoutError(f"execution {exec_id} did not reach terminal state")


def test_top_down_ik_workspace_accuracy_and_yaw_symmetry() -> None:
    kin = PiperKinematics()
    guard = SafetyGuard(kinematics=kin, config=SafetyConfig(z_min_m=0.040))
    home = (0.0, 0.65, -0.65, 0.0, 0.35, 0.0)

    targets = [
        (0.28, 0.00, 0.075, 0.0),
        (0.33, 0.10, 0.075, 0.45),
        (0.30, -0.12, 0.090, -0.80),
        (0.38, 0.14, 0.080, math.pi * 0.75),
        (0.26, -0.15, 0.070, math.pi),
        (0.40, 0.00, 0.085, -math.pi * 0.5),
    ]
    for x, y, z, yaw in targets:
        plan = plan_top_down_grasp(
            kin,
            guard,
            (x, y, z),
            grasp_yaw_rad=yaw,
            approach_height_m=0.09,
            start_joints=home,
        )
        assert plan.grasp.position_error_m < 0.001, f"grasp pos_err={plan.grasp.position_error_m} for {(x, y, z)}"
        assert plan.pre_grasp.position_error_m < 0.001
        assert plan.grasp.links.min_z >= guard.config.z_min_m
        assert plan.pre_grasp.links.min_z >= guard.config.z_min_m


def test_ik_fail_closed_on_table_z_min_and_unreachable_reach() -> None:
    kin = PiperKinematics()
    guard = SafetyGuard(kinematics=kin, config=SafetyConfig(z_min_m=0.040, max_reach_xy_m=0.65))

    with pytest.raises(SafetyViolationError) as exc_z:
        solve_top_down_ik(kin, guard, (0.30, 0.0, 0.01))
    assert exc_z.value.code == "TABLE_Z_MIN_VIOLATION"

    with pytest.raises(SafetyViolationError) as exc_r:
        solve_top_down_ik(kin, guard, (0.80, 0.0, 0.15))
    assert exc_r.value.code == "RADIAL_ENVELOPE_VIOLATION"

    with pytest.raises(SafetyViolationError) as exc_u:
        solve_top_down_ik(kin, guard, (0.62, 0.0, 0.55))
    assert exc_u.value.code == "IK_UNREACHABLE"


def test_kabsch_hand_eye_calibration_accuracy_reflection_and_yaml_roundtrip(tmp_path: Path) -> None:
    pytest.importorskip("numpy")
    gt = default_mock_hand_eye()
    pts_base = [
        (0.22, -0.15, 0.07),
        (0.38, -0.12, 0.09),
        (0.41, 0.13, 0.08),
        (0.24, 0.16, 0.11),
        (0.32, 0.02, 0.24),
        (0.29, -0.07, 0.19),
    ]
    pts_cam = [gt.base_point_to_cam(p) for p in pts_base]

    calib, errs = solve_rigid_transform_kabsch(pts_cam, pts_base)
    assert calib.rms_error_m < 1e-6
    assert max(errs) < 1e-6
    for pc, pb in zip(pts_cam, pts_base):
        assert calib.cam_point_to_base(pc) == pytest.approx(pb, abs=1e-6)

    yaml_path = tmp_path / "hand_eye.yaml"
    calib.to_yaml(yaml_path)
    reloaded = HandEyeCalibration.from_yaml(yaml_path)
    assert reloaded.cam_point_to_base(pts_cam[0]) == pytest.approx(pts_base[0], abs=1e-6)

    # Collinear points must be rejected fail-closed
    collinear_cam = [(0.0, 0.0, 0.5 + 0.05 * i) for i in range(5)]
    collinear_base = [(0.3, 0.0, 0.1 + 0.05 * i) for i in range(5)]
    with pytest.raises(ValueError, match="collinear"):
        solve_rigid_transform_kabsch(collinear_cam, collinear_base)

    # Improper reflection matrix (det = -1) must be rejected by HandEyeCalibration
    bad_mat = (
        (-1.0, 0.0, 0.0, 0.3),
        (0.0, 1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0, 0.7),
        (0.0, 0.0, 0.0, 1.0),
    )
    with pytest.raises(ValueError, match="determinant"):
        HandEyeCalibration(t_base_cam=bad_mat)


def test_mock_rgbd_camera_and_vision_pipeline_accuracy() -> None:
    guard = SafetyGuard(config=SafetyConfig(z_min_m=0.040))
    hand_eye = default_mock_hand_eye()
    cam = MockRgbdCamera(hand_eye=hand_eye)
    cam.connect()
    try:
        pipeline = VisionGraspPipeline(
            camera=cam,
            detector=CompositeDetector(MockObjectDetector(cam)),
            hand_eye=hand_eye,
        )
        loc = pipeline.localize("red cube", safety_guard=guard)
        assert loc.p_base_m == pytest.approx((0.33, 0.10, 0.075), abs=0.002)
        assert loc.estimated_width_m == pytest.approx(0.035, abs=0.002)

        # Missing object fails closed with VisionError
        with pytest.raises(VisionError, match="not detected"):
            pipeline.localize("purple elephant", safety_guard=guard)

        # Negative z_offset pushing target below z_min fails closed with SafetyViolationError
        with pytest.raises(SafetyViolationError) as exc_info:
            pipeline.localize("red cube", safety_guard=guard, z_offset_m=-0.06)
        assert exc_info.value.code == "TABLE_Z_MIN_VIOLATION"
    finally:
        cam.close()


def test_color_blob_detector_on_synthetic_rgbd_frame() -> None:
    pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    guard = SafetyGuard(config=SafetyConfig(z_min_m=0.040))
    hand_eye = default_mock_hand_eye()
    cam = MockRgbdCamera(hand_eye=hand_eye)
    cam.connect()
    try:
        pipeline = VisionGraspPipeline(
            camera=cam,
            detector=CompositeDetector(ColorBlobDetector()),
            hand_eye=hand_eye,
        )
        loc_red = pipeline.localize("red cube", safety_guard=guard)
        assert loc_red.p_base_m == pytest.approx((0.33, 0.10, 0.075), abs=0.005)

        loc_blue_cn = pipeline.localize("蓝色瓶子", safety_guard=guard)
        assert loc_blue_cn.p_base_m == pytest.approx((0.30, -0.12, 0.090), abs=0.005)
    finally:
        cam.close()


def test_adapter_move_cartesian_and_pick_object_and_cancel() -> None:
    adapter, backend = _make_vision_adapter(full_speed_rad_s=12.0)
    try:
        # 1. manipulation.move_cartesian@v1 succeeds accurately
        acc = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.move_cartesian@v1",
                    "attempt_id": "att-cart-1",
                    "execution_generation": 1,
                    "parameters": {"x": 0.32, "y": 0.05, "z": 0.14, "yaw_rad": 0.2, "speed_percent": 15},
                }
            }
        )
        assert acc["state"] == "ACCEPTED"
        adapter.dispatch(str(acc["execution_id"]))
        res = _wait_exec_terminal(adapter, str(acc["execution_id"]))
        assert res["state"] == "COMPLETED"
        tip = adapter.kinematics.forward_kinematics(backend.read_state().joints_rad).gripper_tip_xyz
        assert tip == pytest.approx((0.32, 0.05, 0.14), abs=0.002)

        # 2. manipulation.move_cartesian@v1 rejects z_min violation fail-closed with zero motion
        before_j = backend.read_state().joints_rad
        bad = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.move_cartesian@v1",
                    "attempt_id": "att-cart-oob",
                    "execution_generation": 2,
                    "parameters": {"x": 0.32, "y": 0.0, "z": 0.01, "speed_percent": 15},
                }
            }
        )
        assert bad["rejected"] is True and bad["state"] == "FAILED"
        assert "TABLE_Z_MIN_VIOLATION" in str(bad["detail"])
        assert backend.read_state().joints_rad == before_j

        # 3. manipulation.pick_object@v1 completes end-to-end via RGB-D vision
        acc_pick = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.pick_object@v1",
                    "attempt_id": "att-pick-1",
                    "execution_generation": 3,
                    "parameters": {
                        "target_object": "red cube",
                        "place_pose": "place",
                        "return_pose": "home",
                        "speed_percent": 15,
                    },
                }
            }
        )
        assert acc_pick["state"] == "ACCEPTED"
        adapter.dispatch(str(acc_pick["execution_id"]))
        res_pick = _wait_exec_terminal(adapter, str(acc_pick["execution_id"]))
        assert res_pick["state"] == "COMPLETED", res_pick
        assert backend.disable_arm_calls == 0

        # 4. Missing target object fails closed with safe-state observation and zero DisableArm
        acc_miss = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.pick_object@v1",
                    "attempt_id": "att-pick-miss",
                    "execution_generation": 4,
                    "parameters": {"target_object": "invisible banana", "speed_percent": 15},
                }
            }
        )
        assert acc_miss["state"] == "ACCEPTED"
        adapter.dispatch(str(acc_miss["execution_id"]))
        res_miss = _wait_exec_terminal(adapter, str(acc_miss["execution_id"]))
        assert res_miss["state"] == "FAILED"
        assert "not detected" in str(res_miss["detail"])
        assert backend.disable_arm_calls == 0
    finally:
        adapter.stop()

    # 5. Mid-motion cancel during slow pick_object@v1 triggers active HOLD (NEVER DisableArm)
    slow_adapter, slow_backend = _make_vision_adapter(full_speed_rad_s=1.0)
    try:
        acc_slow = slow_adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.pick_object@v1",
                    "attempt_id": "att-pick-cancel",
                    "execution_generation": 1,
                    "parameters": {"target_object": "blue bottle", "speed_percent": 5},
                }
            }
        )
        exec_id = str(acc_slow["execution_id"])
        slow_adapter.dispatch(exec_id)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not slow_backend.read_state().moving:
            time.sleep(0.02)
        assert slow_backend.read_state().moving is True

        cancel_resp = slow_adapter.cancel({"execution_id": exec_id})
        assert cancel_resp["state"] == "CANCELLED"
        assert cancel_resp["held_without_disable"] is True
        assert slow_backend.disable_arm_calls == 0
        obs = slow_adapter.safe_state_observations()["observations"]
        assert any(
            o["execution_id"] == "att-pick-cancel"
            and o["command_id"] == "cancel-att-pick-cancel"
            and o["assurance"] == "device-observation"
            and o["safe_state"] is True
            for o in obs
        )
    finally:
        slow_adapter.stop()


def test_http_vision_and_ik_dry_run_endpoints() -> None:
    adapter, backend = _make_vision_adapter()
    server = PiperHttpServer(("127.0.0.1", 0), adapter)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        code, ready = _http_json(f"{base}/v1/capabilities/manipulation.pick_object@v1")
        assert code == 200 and ready["state"] == "READY"

        code, ready_cart = _http_json(f"{base}/v1/capabilities/manipulation.move_cartesian@v1")
        assert code == 200 and ready_cart["state"] == "READY"

        code, vstat = _http_json(f"{base}/v1/vision/status")
        assert code == 200 and vstat["ready"] is True

        before_joints = backend.read_state().joints_rad
        code, det = _http_json(
            f"{base}/v1/vision/detect",
            method="POST",
            payload={"target_object": "red cube", "solve_ik": True},
        )
        assert code == 200
        assert det["dry_run"] is True
        assert det["localization"]["p_base_m"] == pytest.approx([0.33, 0.10, 0.075], abs=0.002)
        assert det["grasp_plan"]["reachable"] is True
        assert det["grasp_plan"]["grasp_pos_error_mm"] < 1.0
        # Dry-run MUST NOT move the arm or issue stop/disable calls
        assert backend.read_state().joints_rad == before_joints
        assert backend.read_state().moving is False
        assert backend.hold_stop_calls == 0
        assert backend.disable_arm_calls == 0

        code, ik_ok = _http_json(
            f"{base}/v1/ik/solve",
            method="POST",
            payload={"x": 0.34, "y": -0.08, "z": 0.085, "approach_height_m": 0.09},
        )
        assert code == 200 and ik_ok["dry_run"] is True
        assert ik_ok["grasp"]["position_error_mm"] < 1.0
        assert backend.read_state().joints_rad == before_joints

        # Invalid target returns 422
        code, err = _http_json(
            f"{base}/v1/vision/detect",
            method="POST",
            payload={"target_object": "nonexistent widget"},
        )
        assert code == 422 and err["code"] == "VISION_ERROR"
    finally:
        server.shutdown()
        server.server_close()
        adapter.stop()


def test_real_gemini_camera_requires_explicit_hand_eye() -> None:
    parser = build_parser()
    args = parser.parse_args(["--backend", "piper_sdk", "--camera", "gemini336l"])
    with pytest.raises(ValueError, match="--hand-eye"):
        _build_vision_pipeline(args)

    # Without vision, pick_object@v1 reports UNAVAILABLE while move_cartesian@v1 stays READY
    guard = SafetyGuard()
    poses = PoseLibrary.from_yaml(POSES_YAML, guard)
    backend = MockPiperBackend(initial_joints_rad=poses.get("rest").joints_rad)
    adapter = PiperAdapter(backend=backend, safety_guard=guard, poses=poses, vision=None)
    adapter.start()
    try:
        assert adapter.readiness("manipulation.pick_object@v1")["state"] == "UNAVAILABLE"
        assert adapter.readiness("manipulation.move_cartesian@v1")["state"] == "READY"
    finally:
        adapter.stop()


def test_pick_object_reports_carrier_repositioning_hint_when_place_target_out_of_reach() -> None:
    """When a mobile carrier (e.g. robot dog basket) parks outside verified drop reach, fail closed with dx/dy hints."""
    cfg = SafetyConfig(
        z_min_m=0.020,
        gripper_max_m=0.095,
        stop_settle_duration_s=0.05,
        drop_zone=DropZoneConfig(x_min_m=-0.30, x_max_m=0.36, y_min_m=0.35, y_max_m=0.66, z_min_m=-0.22),
    )
    guard = SafetyGuard(config=cfg)
    poses = PoseLibrary.from_yaml(POSES_YAML, guard)
    backend = MockPiperBackend(
        initial_joints_rad=poses.get("rest").joints_rad,
        safety_config=cfg,
        full_speed_rad_s=12.0,
    )
    hand_eye = default_mock_hand_eye()
    scene_objects = {
        "red cube": {
            "xyz_base": (0.33, 0.10, 0.075),
            "color_bgr": (20, 20, 225),
            "width_m": 0.035,
            "yaw_rad": 0.0,
        },
        "near dog basket": {
            "xyz_base": (0.10, 0.48, -0.17),
            "color_bgr": (40, 200, 40),
            "width_m": 0.14,
            "yaw_rad": 0.0,
        },
        "far dog basket": {
            "xyz_base": (0.18, 0.72, -0.17),
            "color_bgr": (40, 160, 240),
            "width_m": 0.14,
            "yaw_rad": 0.0,
        },
    }
    cam = MockRgbdCamera(hand_eye=hand_eye, scene_objects=scene_objects, width=1280, height=720)
    pipeline = VisionGraspPipeline(
        camera=cam,
        detector=CompositeDetector(MockObjectDetector(cam)),
        hand_eye=hand_eye,
    )
    adapter = PiperAdapter(backend=backend, safety_guard=guard, poses=poses, vision=pipeline)
    adapter.start()
    try:
        # 1. In-reach off-desk basket reports in_drop_zone=True in dry_run_detect
        det_near = adapter.dry_run_detect({"target_object": "near dog basket", "solve_ik": False})
        assert det_near["drop_zone_check"]["in_drop_zone"] is True
        assert det_near["drop_zone_check"]["dx_m"] == 0.0
        assert det_near["drop_zone_check"]["dy_m"] == 0.0

        # 2. Out-of-reach carrier fails closed BEFORE any motor motion with actionable movement hints
        before_joints = backend.read_state().joints_rad
        acc = adapter.accept(
            {
                "invocation": {
                    "operation": "manipulation.pick_object@v1",
                    "attempt_id": "att-pick-far-dog",
                    "execution_generation": 1,
                    "parameters": {
                        "target_object": "red cube",
                        "place_target": "far dog basket",
                        "speed_percent": 15,
                    },
                }
            }
        )
        assert acc["state"] == "ACCEPTED"
        adapter.dispatch(str(acc["execution_id"]))
        res = _wait_exec_terminal(adapter, str(acc["execution_id"]))
        assert res["state"] == "FAILED"
        detail = str(res["detail"])
        assert "PLACE_TARGET_OUT_OF_REACH" in detail
        assert "suggested carrier adjustment" in detail
        assert backend.read_state().joints_rad == before_joints
        assert backend.disable_arm_calls == 0
    finally:
        adapter.stop()


def test_readonly_preview_server_serves_hud_and_blocks_mutations() -> None:
    pytest.importorskip("numpy")
    adapter, backend = _make_vision_adapter()
    # Populate a last_localization via dry-run so HUD renders the green detection overlay
    adapter.dry_run_detect({"target_object": "red cube", "solve_ik": True})

    preview = PiperPreviewServer(("127.0.0.1", 0), adapter, default_jpeg_quality=88)
    port = preview.server_address[1]
    thread = threading.Thread(target=preview.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. GET / serves HTML page
        with urllib.request.urlopen(f"{base}/", timeout=5.0) as resp:  # noqa: S310
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "STRICT READ-ONLY" in html

        # 2. GET /status returns strictly read-only telemetry
        code, st = _http_json(f"{base}/status")
        assert code == 200
        assert st["read_only"] is True
        assert st["camera"]["source"] == "mock-gemini-336l"
        assert st["arm"]["node_id"] == "piper-arm-01"
        assert st["vision"]["last_localization"]["target_object"] == "red cube"

        # 3. GET /frame.jpg returns valid JPEG bytes on demand
        with urllib.request.urlopen(f"{base}/frame.jpg?q=90", timeout=5.0) as resp:  # noqa: S310
            assert resp.status == 200
            assert resp.headers.get("Content-Type") == "image/jpeg"
            jpg = resp.read()
            assert jpg[:2] == b"\xff\xd8" and len(jpg) > 500

        # 4. All mutation / control-plane paths must be strictly blocked (405 / 404)
        code, _ = _http_json(f"{base}/v1/executions", method="POST", payload={"invocation": {}})
        assert code == 405
        code, _ = _http_json(f"{base}/v1/safe-disable", method="POST", payload={"confirm_safe_disable": True})
        assert code == 405
        code, _ = _http_json(f"{base}/status", method="POST", payload={})
        assert code == 405
        code, _ = _http_json(f"{base}/v1/health", method="GET")
        assert code == 404

        assert backend.disable_arm_calls == 0
        assert backend.hold_stop_calls == 0
    finally:
        preview.shutdown()
        preview.server_close()
        adapter.stop()

