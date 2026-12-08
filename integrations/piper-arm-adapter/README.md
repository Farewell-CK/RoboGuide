# AgileX PiPER Thin RoboGuide Adapter (`piper-arm-adapter`)

Thin deployment-side Local EAIOS HTTP adapter for the **AgileX PiPER 6-DoF robotic arm + 100 mm parallel gripper**, enabling PiPER to join a RoboGuide cluster (`roboguide.node-config/v0.13`, paper F5 / RQ4 heterogeneous extensibility) with **0 LOC changes to RoboGuide Rust Core**.

## Two-Repository Architecture (Mirrors `robonix` + `integrations/robonix-task`)

All standalone arm kinematics, IK, zoned 3-D safety geofence, hardware drivers, RGB-D/VLM vision, 30 fps live HUD preview, and calibration utilities live in the independent **`piper-workbench`** package (`DEAIOS/piper-workbench`, zero RoboGuide dependency).

This directory (`integrations/piper-arm-adapter/`) holds **only** the thin RoboGuide execution-session glue:

- `piper_arm_adapter/adapter.py` — `manipulation.{home,move_joint,gripper,pick_and_place,move_cartesian,pick_object}@v1` state machine, attempt-bound `roboguide.safe-state-observation/v0.2`, `roboguide.execution-progress/v0.1`, and fail-closed `PLACE_TARGET_OUT_OF_REACH` carrier repositioning hints (`dx_m` / `dy_m`).
- `piper_arm_adapter/http_service.py` — Loopback-only (`127.0.0.1:18210`) HTTP execution control plane.
- `piper_arm_adapter/__main__.py` — CLI wiring `piper_workbench` + `PiperHttpServer` + optional strictly read-only `PiperPreviewServer` (`:8088`).
- `poses.yaml` — Deployment semantic pose table (hot-reloadable via `POST /v1/poses/reload`).
- `deploy/` — Systemd unit templates (`rg-piper-adapter.service`, `rg-piper-node.service`).

## Hardware Safety Red Lines (Enforced in Code)

1. **No-drop Cancel / SafetyStop**: `POST /v1/executions/cancel` and `SafetyStop` **NEVER** call `DisableArm` and **NEVER** trigger damped-fall `MotionCtrl_1(0x01)`. They immediately latch active position-hold (`HOLD`) and wait for `max(|dq/dt|) <= 0.02 rad/s` for `150 ms` before publishing attempt-bound `roboguide.safe-state-observation/v0.2` (`assurance: "device-observation"`). Graceful `SIGTERM` restarts call `DisconnectPort()` only (zero arm drop).
2. **Explicit Safe Disable Only**: `DisableArm` is gated behind `POST /v1/safe-disable` with `{"confirm_safe_disable": true}` and permitted only after settling at `rest`.
3. **Zoned 3-D Fail-Closed Geofence & Speed Cap**:
   - First-day hardware speed cap: `--max-speed-percent 15 --default-speed-percent 10` (default cap `<= 20%`).
   - All 6 joints checked against shrunk URDF soft limits (`0.05 rad` margin) and gripper width (`0.0..0.095 m`).
   - Tabletop `z_min` (`--z-min 0.020`) + 3-D desk/cabinet collision exclusion box + optional off-desk handover descent (`--drop-zone-z-min=-0.22 --drop-zone-bounds=-0.30,0.36,0.35,0.66`) verified across elbow, wrist, flange, gripper base, tip, and interpolated motion waypoints.
   - Real `--camera gemini336l` strictly requires a calibrated `--hand-eye hand_eye.yaml`; `pick_object@v1` validates the entire multi-segment trajectory fail-closed before enabling motors, and surfaces `PLACE_TARGET_OUT_OF_REACH` with suggested `(dx_m, dy_m)` carrier adjustments if an off-desk target (e.g. mobile robot dog cargo box) parks outside verified reach (`r <= 0.60 m`).
4. **Control / Preview Isolation**: Control plane binds strictly to `127.0.0.1:18210`; optional live video HUD (`--preview-host 0.0.0.0 --preview-port 8088`) is strictly read-only (`GET` only; any mutation returns `405`).

## HTTP API (`127.0.0.1:18210`)

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/health` | LocalSystem health (`ONLINE` / `DEGRADED` / `OFFLINE`) |
| `GET` | `/v1/state` | Live telemetry: 6 joints, velocities, gripper, FK, vision status, faults, voltage, `safe_state` |
| `GET` | `/v1/capabilities/<contract>` | Per-capability readiness (`READY` / `UNAVAILABLE`) |
| `GET` | `/v1/executions/safe-state` | Attempt-bound `roboguide.safe-state-observation/v0.2` |
| `GET` | `/v1/executions/progress` | `roboguide.execution-progress/v0.1` |
| `GET` | `/v1/poses` | Current validated semantic pose table (`poses.yaml`) |
| `GET` | `/v1/vision/status` | Read-only camera, detector, hand-eye calibration & last localization telemetry |
| `POST` | `/v1/vision/detect` | Dry-run RGB-D localization + drop-zone check + IK feasibility preview (**zero arm motion**) |
| `POST` | `/v1/ik/solve` | Dry-run 6-DoF DLS IK & safety geofence check (**zero arm motion**) |
| `POST` | `/v1/poses/reload` | Hot-reload `poses.yaml` after teach recording (zero code change) |
| `POST` | `/v1/executions` | Accept & dispatch `manipulation.{home,move_joint,gripper,pick_and_place,move_cartesian,pick_object}@v1` |
| `POST` | `/v1/executions/status` | Poll execution state (`ACCEPTED`/`RUNNING`/`COMPLETED`/`FAILED`/`CANCELLED`) |
| `POST` | `/v1/executions/cancel` | Trigger active position-hold stop (never disables torque) |
| `POST` | `/v1/safe-disable` | Explicit park-at-rest + `DisableArm` (requires `confirm_safe_disable: true`) |

## Quick Start

Install the standalone arm core first, then run the thin adapter:

```bash
pip install -e ../piper-workbench --no-build-isolation --no-deps
python3 -m piper_arm_adapter --backend mock --host 127.0.0.1 --port 18210
pytest tests/ -v
```

### Real Hardware Example (`aibox` with Gemini 336L + VLM + 30 fps Read-Only Preview)

```bash
source ~/roboguide-piper/env.vlm.sh   # VLM_API_URL / VLM_API_KEY / VLM_MODEL (chmod 600, never committed)
python3 -m piper_arm_adapter \
  --backend piper_sdk --can-channel can0 \
  --camera gemini336l --detector vlm_http \
  --hand-eye ~/roboguide-piper/hand_eye.yaml \
  --z-min 0.020 --drop-zone-z-min=-0.22 --drop-zone-bounds=-0.30,0.36,0.35,0.66 \
  --max-speed-percent 15 --default-speed-percent 10 --gripper-max-m 0.095 \
  --host 127.0.0.1 --port 18210 \
  --preview-host 0.0.0.0 --preview-port 8088
```

Hardware preflight, CAN setup, read-only probes, drag-teach pose recording, and ArUco eye-to-hand calibration scripts live in `piper-workbench/scripts/`.
