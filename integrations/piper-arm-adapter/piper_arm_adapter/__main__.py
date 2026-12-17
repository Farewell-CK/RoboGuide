"""CLI entry point for the AgileX PiPER thin HTTP adapter."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from pathlib import Path

from .adapter import PiperAdapter
from .http_service import PiperHttpServer
from piper_workbench.backends import ArmBackend, MockPiperBackend, PiperSdkBackend, RobonixPiperBackend
from piper_workbench.kinematics import PiperKinematics
from piper_workbench.poses import PoseLibrary
from piper_workbench.preview_server import PiperPreviewServer
from piper_workbench.safety import DropZoneConfig, SafetyConfig, SafetyGuard
from piper_workbench.vision import (
    ColorBlobDetector,
    CompositeDetector,
    HandEyeCalibration,
    MockObjectDetector,
    MockRgbdCamera,
    ObjectDetector,
    OpenAICompatVlmDetector,
    OrbbecGeminiCamera,
    VisionGraspPipeline,
    default_mock_hand_eye,
)

DEFAULT_POSES_PATH = Path(__file__).resolve().parent.parent / "poses.yaml"


def build_parser() -> argparse.ArgumentParser:
    """Build command-line argument parser for ``python -m piper_arm_adapter``."""
    parser = argparse.ArgumentParser(
        prog="piper_arm_adapter",
        description="AgileX PiPER 6-DoF thin HTTP adapter for RoboGuide Node Service.",
    )
    parser.add_argument(
        "--backend",
        choices=("mock", "piper_sdk", "robonix"),
        default="mock",
        help="Execution backend (default: mock).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=18210, help="HTTP bind port (default: 18210).")
    parser.add_argument("--node-id", default="piper-arm-01", help="Logical node identifier.")
    parser.add_argument(
        "--poses",
        type=Path,
        default=DEFAULT_POSES_PATH,
        help="Path to semantic named pose YAML file.",
    )
    parser.add_argument(
        "--urdf",
        type=Path,
        default=None,
        help="Optional explicit path to piper_with_gripper.urdf (defaults to built-in URDF chain).",
    )
    parser.add_argument(
        "--can-channel",
        default="can0",
        help="SocketCAN interface for --backend piper_sdk (default: can0).",
    )
    parser.add_argument(
        "--robonix-endpoint",
        default="http://127.0.0.1:50091",
        help="Robonix endpoint URL for --backend robonix.",
    )
    parser.add_argument(
        "--max-speed-percent",
        type=int,
        default=20,
        help="Maximum allowed joint speed percentage (default: 20, day-1 safe ceiling).",
    )
    parser.add_argument(
        "--default-speed-percent",
        type=int,
        default=15,
        help="Default joint speed percentage when omitted in task parameters (default: 15).",
    )
    parser.add_argument(
        "--z-min",
        type=float,
        default=0.040,
        help="Tabletop electronic geofence z_min in metres in base_link frame (default: 0.040).",
    )
    parser.add_argument(
        "--drop-zone-z-min",
        type=float,
        default=None,
        help="Optional off-desk handover drop-zone z_min (e.g. -0.22 m) for robot-dog basket entry; "
        "keeps tabletop z_min & 3-D desk/cabinet collision box strictly enforced.",
    )
    parser.add_argument(
        "--drop-zone-bounds",
        default="-0.30,0.36,0.35,0.66",
        help="Comma-separated x_min,x_max,y_min,y_max (m) for --drop-zone-z-min (default: -0.30,0.36,0.35,0.66).",
    )
    parser.add_argument(
        "--gripper-max-m",
        type=float,
        default=0.095,
        help="Physical parallel gripper max opening in metres (default: 0.095 for 100mm gripper).",
    )
    parser.add_argument(
        "--soft-limit-margin-rad",
        type=float,
        default=0.05,
        help="Inward safety shrink margin from URDF joint limits in radians (default: 0.05).",
    )
    parser.add_argument(
        "--mock-full-speed-rad-s",
        type=float,
        default=2.0,
        help="Simulated 100%% angular velocity for --backend mock (default: 2.0 rad/s).",
    )
    parser.add_argument(
        "--camera",
        choices=("auto", "none", "mock", "gemini336l"),
        default="auto",
        help="RGB-D camera source (auto => mock when --backend mock, else none).",
    )
    parser.add_argument(
        "--detector",
        choices=("auto", "mock", "color_blob", "vlm_http"),
        default="auto",
        help="2-D object detector (auto => mock for mock camera, color_blob for gemini336l).",
    )
    parser.add_argument(
        "--hand-eye",
        type=Path,
        default=None,
        help="Path to calibrated hand_eye.yaml (required when --camera gemini336l).",
    )
    parser.add_argument(
        "--vlm-url",
        default=None,
        help="OpenAI-compatible VLM base URL for --detector vlm_http (e.g. http://127.0.0.1:8000/v1).",
    )
    parser.add_argument(
        "--vlm-model",
        default="Qwen/Qwen2.5-VL-7B-Instruct",
        help="Model name for --detector vlm_http.",
    )
    parser.add_argument(
        "--vlm-api-key-env",
        default="OPENAI_API_KEY",
        help="Environment variable storing optional Bearer token for --detector vlm_http.",
    )
    parser.add_argument(
        "--vision-min-confidence",
        type=float,
        default=0.50,
        help="Minimum detector confidence required before grasping (default: 0.50).",
    )
    parser.add_argument(
        "--camera-width",
        type=int,
        default=1280,
        help="Preferred RGB camera width for --camera gemini336l (default: 1280, falls back cleanly).",
    )
    parser.add_argument(
        "--camera-height",
        type=int,
        default=720,
        help="Preferred RGB camera height for --camera gemini336l (default: 720, falls back cleanly).",
    )
    parser.add_argument(
        "--camera-fps",
        type=int,
        default=30,
        help="Preferred RGB-D capture FPS for --camera gemini336l (default: 30).",
    )
    parser.add_argument(
        "--preview-host",
        default="0.0.0.0",
        help="Bind address for optional read-only browser preview server (default: 0.0.0.0).",
    )
    parser.add_argument(
        "--preview-port",
        type=int,
        default=None,
        help="Enable strictly read-only browser preview server on this port (e.g. 8088). Disabled when omitted.",
    )
    parser.add_argument(
        "--preview-jpeg-quality",
        type=int,
        default=88,
        help="Default JPEG quality for read-only /frame.jpg preview (default: 88).",
    )
    parser.add_argument("--log-level", default="INFO", help="Python logging level.")
    return parser


def _build_vision_pipeline(args: argparse.Namespace) -> VisionGraspPipeline | None:
    camera_mode = args.camera
    if camera_mode == "auto":
        camera_mode = "mock" if args.backend == "mock" else "none"
    if camera_mode == "none":
        return None

    detector_mode = args.detector
    if detector_mode == "auto":
        detector_mode = "mock" if camera_mode == "mock" else "color_blob"

    if camera_mode == "mock":
        hand_eye = HandEyeCalibration.from_yaml(args.hand_eye) if args.hand_eye is not None else default_mock_hand_eye()
        camera: MockRgbdCamera | OrbbecGeminiCamera = MockRgbdCamera(hand_eye=hand_eye)
    elif camera_mode == "gemini336l":
        if args.hand_eye is None:
            raise ValueError(
                "--hand-eye <path/to/hand_eye.yaml> is required for --camera gemini336l "
                "(run scripts/calibrate_hand_eye.py first; mock calibration is never used on real hardware)"
            )
        hand_eye = HandEyeCalibration.from_yaml(args.hand_eye)
        # Always run thread-safe background 15fps cache in the adapter process so
        # vision localization and optional read-only browser preview share one USB stream safely.
        camera = OrbbecGeminiCamera(
            width=getattr(args, "camera_width", 1280),
            height=getattr(args, "camera_height", 720),
            fps=getattr(args, "camera_fps", 15),
            background_stream=True,
        )
    else:
        raise ValueError(f"unsupported camera mode: {camera_mode}")

    primary: ObjectDetector
    if detector_mode == "mock":
        if not isinstance(camera, MockRgbdCamera):
            raise ValueError("--detector mock requires --camera mock")
        primary = MockObjectDetector(camera)
    elif detector_mode == "color_blob":
        primary = ColorBlobDetector()
    elif detector_mode == "vlm_http":
        if not args.vlm_url:
            raise ValueError("--vlm-url is required when --detector vlm_http")
        primary = OpenAICompatVlmDetector(
            base_url=args.vlm_url,
            model=args.vlm_model,
            api_key_env=args.vlm_api_key_env,
        )
    else:
        raise ValueError(f"unsupported detector mode: {detector_mode}")

    return VisionGraspPipeline(
        camera=camera,
        detector=CompositeDetector(primary),
        hand_eye=hand_eye,
        min_confidence=args.vision_min_confidence,
    )


def create_adapter(args: argparse.Namespace) -> PiperAdapter:
    """Instantiate kinematics, SafetyGuard, poses, backend, optional vision, and PiperAdapter."""
    kinematics = PiperKinematics.from_urdf(args.urdf) if args.urdf is not None else PiperKinematics()
    drop_zone: DropZoneConfig | None = None
    dz_z_min = getattr(args, "drop_zone_z_min", None)
    if dz_z_min is not None:
        raw_bounds = str(getattr(args, "drop_zone_bounds", "-0.30,0.36,0.35,0.66"))
        parts = [float(p.strip()) for p in raw_bounds.split(",")]
        if len(parts) != 4:
            raise ValueError(f"--drop-zone-bounds must be 4 comma-separated floats, got {raw_bounds!r}")
        drop_zone = DropZoneConfig(
            x_min_m=parts[0],
            x_max_m=parts[1],
            y_min_m=parts[2],
            y_max_m=parts[3],
            z_min_m=float(dz_z_min),
        )
    safety_config = SafetyConfig(
        soft_limit_margin_rad=args.soft_limit_margin_rad,
        gripper_max_m=args.gripper_max_m,
        z_min_m=args.z_min,
        drop_zone=drop_zone,
        default_speed_percent=min(args.default_speed_percent, args.max_speed_percent),
        max_speed_percent=args.max_speed_percent,
    )
    guard = SafetyGuard(kinematics=kinematics, config=safety_config)
    poses = PoseLibrary.from_yaml(args.poses, guard)

    backend: ArmBackend
    if args.backend == "mock":
        backend = MockPiperBackend(
            initial_joints_rad=poses.get("rest").joints_rad,
            initial_gripper_width_m=poses.get("rest").gripper_width_m or 0.005,
            safety_config=safety_config,
            full_speed_rad_s=args.mock_full_speed_rad_s,
        )
    elif args.backend == "piper_sdk":
        backend = PiperSdkBackend(
            can_channel=args.can_channel,
            safety_config=safety_config,
        )
    else:
        backend = RobonixPiperBackend(
            endpoint=args.robonix_endpoint,
            safety_config=safety_config,
        )

    vision = _build_vision_pipeline(args)

    return PiperAdapter(
        backend=backend,
        safety_guard=guard,
        poses=poses,
        node_id=args.node_id,
        vision=vision,
    )


def main(argv: list[str] | None = None) -> int:
    """Run the PiPER HTTP adapter until interrupted."""
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    adapter = create_adapter(args)
    adapter.start()
    server = PiperHttpServer((args.host, args.port), adapter)

    preview_server: PiperPreviewServer | None = None
    preview_thread: threading.Thread | None = None
    if args.preview_port is not None:
        preview_server = PiperPreviewServer(
            (args.preview_host, args.preview_port),
            adapter,
            default_jpeg_quality=args.preview_jpeg_quality,
        )
        preview_thread = threading.Thread(
            target=preview_server.serve_forever,
            name="piper-readonly-preview",
            daemon=True,
        )
        preview_thread.start()

    def _shutdown_handler(signum: int, _frame: object) -> None:
        logging.getLogger("roboguide.piper_adapter").info(
            "Received signal %s; shutting down HTTP server (HOLD only, no DisableArm)", signum
        )
        threading.Thread(target=server.shutdown, daemon=True).start()
        if preview_server is not None:
            threading.Thread(target=preview_server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown_handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown_handler)

    logging.getLogger("roboguide.piper_adapter").info(
        "PiPER adapter listening on http://%s:%d (backend=%s, max_speed=%d%%, z_min=%.3fm, preview=%s)",
        args.host,
        args.port,
        args.backend,
        adapter.safety_guard.config.max_speed_percent,
        adapter.safety_guard.config.z_min_m,
        f"http://{args.preview_host}:{args.preview_port} (READ-ONLY)" if preview_server is not None else "disabled",
    )
    try:
        server.serve_forever()
    finally:
        if preview_server is not None:
            preview_server.shutdown()
            preview_server.server_close()
        server.server_close()
        adapter.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
