#!/usr/bin/env python3
"""Isolated local Mock E2E closed-loop verification for AgileX PiPER + RoboGuide.

Spawns all three processes on freshly allocated ephemeral loopback ports inside
a temporary directory (never touching ThinkPad production ports or databases):
  1. ``piper_arm_adapter --backend mock``
  2. ``integration-server`` (RoboGuide Controller)
  3. ``roboguide-node`` (configured with ``roboguide.node-config/v0.13``)

Verifies the full 5-phase closed loop:
  Phase 1: Registration & per-capability readiness (4 manipulation.*@v1 contracts READY)
  Phase 2: Sequential multi-task execution (mission-piper-smoke.json -> Completed)
  Phase 3: Mid-motion Cancel / SafetyStop -> HOLD (disable_arm_calls == 0) + StopConfirmed -> Cancelled
  Phase 4: Fail-closed out-of-bounds tabletop z_min rejection -> Failed with ZERO joint motion
  Phase 5: roboguide-node restart & reconnect + post-reconnect mission execution -> Completed
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SCENARIO_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCENARIO_DIR.parent.parent
ADAPTER_DIR = REPO_ROOT / "integrations" / "piper-arm-adapter"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout_s: float = 5.0,
) -> tuple[int, Any]:
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return err.code, parsed


def _wait_until(
    description: str,
    predicate: Any,
    *,
    timeout_s: float = 20.0,
    interval_s: float = 0.15,
) -> Any:
    deadline = time.monotonic() + timeout_s
    last_err: str | None = None
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        time.sleep(interval_s)
    raise TimeoutError(f"Timed out after {timeout_s}s waiting for: {description} (last_err={last_err})")


def _resolve_binary(name: str, explicit: Path | None) -> Path:
    if explicit is not None:
        if not explicit.exists():
            raise FileNotFoundError(f"Specified binary not found: {explicit}")
        return explicit
    suffix = ".exe" if os.name == "nt" else ""
    candidates = [
        REPO_ROOT / "target" / "debug" / f"{name}{suffix}",
        REPO_ROOT / "target" / "release" / f"{name}{suffix}",
    ]
    for path in candidates:
        if path.exists():
            return path
    raise FileNotFoundError(
        f"Could not locate `{name}` binary under {REPO_ROOT / 'target'}. "
        f"Build first with: cargo build -p roboguide-node -p integration-server"
    )


def _terminate_process(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3.0)


def _find_node_in_inventory(inventory: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    nodes = inventory.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if isinstance(node, dict) and node.get("node_id") == node_id:
                return node
    return None


def _node_has_ready_contracts(node_entry: dict[str, Any], expected: set[str]) -> bool:
    health = str(node_entry.get("reported_health", node_entry.get("health", ""))).lower()
    liveness = str(node_entry.get("liveness", "")).lower()
    if health != "online":
        return False
    if liveness and liveness not in {"reachable", "alive", "live", "online"}:
        return False
    contracts = node_entry.get("contracts")
    if isinstance(contracts, list):
        available = {c for c in contracts if isinstance(c, str)}
        if expected.issubset(available):
            return True
    profiles = node_entry.get("capability_profiles") or []
    ready: set[str] = set()
    for prof in profiles:
        if not isinstance(prof, dict):
            continue
        contract = prof.get("contract")
        is_ready = prof.get("ready") is True or str(prof.get("readiness", "")).lower() == "ready"
        if isinstance(contract, str) and is_ready:
            ready.add(contract)
    return expected.issubset(ready)


def _tail_file(path: Path, max_lines: int = 30) -> str:
    if not path.exists():
        return "(no log)"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])


def run_e2e(
    *,
    server_bin: Path,
    node_bin: Path,
    keep_temp: bool = False,
) -> dict[str, Any]:
    grpc_port = _free_port()
    http_port = _free_port()
    artifact_port = _free_port()
    adapter_port = _free_port()

    controller_http = f"http://127.0.0.1:{http_port}"
    adapter_http = f"http://127.0.0.1:{adapter_port}"

    tmp_ctx = tempfile.TemporaryDirectory(prefix="roboguide-piper-e2e-")
    tmp_dir = Path(tmp_ctx.name)
    if keep_temp:
        tmp_ctx._finalizer.detach()  # type: ignore[attr-defined]

    db_path = tmp_dir / "controller.sqlite3"
    artifact_dir = tmp_dir / "artifacts"
    node_state_dir = tmp_dir / "node-state"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    node_state_dir.mkdir(parents=True, exist_ok=True)

    # Render isolated node.piper.e2e.toml from template
    template_text = (SCENARIO_DIR / "node.piper.toml.template").read_text(encoding="utf-8")
    rendered_toml = (
        template_text.replace("__NODE_ID__", "piper-arm-01")
        .replace("__CONTROLLER_ENDPOINT__", f"http://127.0.0.1:{grpc_port}")
        .replace("__ADAPTER_ENDPOINT__", adapter_http)
        .replace("__NODE_STATE_DIR__", node_state_dir.as_posix())
    )
    node_toml_path = tmp_dir / "node.piper.e2e.toml"
    node_toml_path.write_text(rendered_toml, encoding="utf-8")

    adapter_log_path = tmp_dir / "piper-adapter.log"
    server_log_path = tmp_dir / "integration-server.log"
    node_log_path = tmp_dir / "roboguide-node.log"

    adapter_proc: subprocess.Popen[Any] | None = None
    server_proc: subprocess.Popen[Any] | None = None
    node_proc: subprocess.Popen[Any] | None = None

    summary: dict[str, Any] = {
        "ports": {
            "controller_grpc": grpc_port,
            "controller_http": http_port,
            "artifact_http": artifact_port,
            "piper_adapter_http": adapter_port,
        },
        "temp_dir": str(tmp_dir),
        "phases": {},
    }

    expected_contracts = {
        "manipulation.home@v1",
        "manipulation.move_joint@v1",
        "manipulation.gripper@v1",
        "manipulation.pick_and_place@v1",
        "manipulation.move_cartesian@v1",
        "manipulation.pick_object@v1",
    }

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    pp_entries = [str(ADAPTER_DIR)]
    # Resolve standalone `piper-workbench` repo automatically when not pip-installed
    workbench_candidates = [
        Path(env["PIPER_WORKBENCH_DIR"]) if env.get("PIPER_WORKBENCH_DIR") else None,
        REPO_ROOT.parent / "piper-workbench",
        Path.home() / "piper-workbench",
    ]
    for cand in workbench_candidates:
        if cand is not None and (cand / "piper_workbench").is_dir():
            pp_entries.append(str(cand))
            break
    if existing_pp:
        pp_entries.append(existing_pp)
    env["PYTHONPATH"] = os.pathsep.join(pp_entries)
    env["PYTHONUNBUFFERED"] = "1"

    try:
        # 1. Start piper_arm_adapter --backend mock
        adapter_log = adapter_log_path.open("w", encoding="utf-8")
        adapter_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "piper_arm_adapter",
                "--backend",
                "mock",
                "--host",
                "127.0.0.1",
                "--port",
                str(adapter_port),
                "--node-id",
                "piper-arm-01",
                "--poses",
                str(ADAPTER_DIR / "poses.yaml"),
                "--max-speed-percent",
                "20",
                "--default-speed-percent",
                "15",
                "--mock-full-speed-rad-s",
                "6.0",
            ],
            cwd=str(ADAPTER_DIR),
            env=env,
            stdout=adapter_log,
            stderr=subprocess.STDOUT,
        )

        _wait_until(
            "piper_arm_adapter /v1/health ONLINE",
            lambda: _http_json(f"{adapter_http}/v1/health")[1].get("state") == "ONLINE",
            timeout_s=15.0,
        )

        # 2. Start isolated integration-server
        server_log = server_log_path.open("w", encoding="utf-8")
        server_proc = subprocess.Popen(
            [
                str(server_bin),
                f"127.0.0.1:{grpc_port}",
                str(db_path),
                f"127.0.0.1:{http_port}",
                f"127.0.0.1:{artifact_port}",
                str(artifact_dir),
            ],
            cwd=str(tmp_dir),
            env=env,
            stdout=server_log,
            stderr=subprocess.STDOUT,
        )

        _wait_until(
            "integration-server /healthz 200",
            lambda: _http_json(f"{controller_http}/healthz")[0] == 200,
            timeout_s=15.0,
        )

        # 3. Start roboguide-node
        node_log = node_log_path.open("a", encoding="utf-8")
        node_proc = subprocess.Popen(
            [str(node_bin), str(node_toml_path)],
            cwd=str(tmp_dir),
            env=env,
            stdout=node_log,
            stderr=subprocess.STDOUT,
        )

        # =====================================================================
        # PHASE 1: Registration & Per-Capability Readiness
        # =====================================================================
        t0 = time.monotonic()

        def _check_registered() -> dict[str, Any] | None:
            code, inv = _http_json(f"{controller_http}/v1/inventory")
            if code != 200 or not isinstance(inv, dict):
                return None
            entry = _find_node_in_inventory(inv, "piper-arm-01")
            if entry is not None and _node_has_ready_contracts(entry, expected_contracts):
                return entry
            return None

        node_entry = _wait_until("piper-arm-01 registered with 6 READY capabilities", _check_registered, timeout_s=20.0)
        summary["phases"]["phase1_registration"] = {
            "passed": True,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "node_id": node_entry["node_id"],
            "reported_health": node_entry.get("reported_health", node_entry.get("health")),
            "liveness": node_entry.get("liveness"),
            "ready_contracts": sorted(expected_contracts),
        }

        # =====================================================================
        # PHASE 2: Sequential Multi-Task Execution (mission-piper-smoke.json)
        # =====================================================================
        t0 = time.monotonic()
        smoke_plan = json.loads((SCENARIO_DIR / "mission-piper-smoke.json").read_text(encoding="utf-8"))
        code, submit_resp = _http_json(f"{controller_http}/v1/missions", method="POST", payload=smoke_plan)
        assert code in (200, 202), f"Phase 2 submit failed: {code} {submit_resp}"

        smoke_final = _wait_until(
            "mission-piper-smoke-001 Completed",
            lambda: (
                m
                if (m := _http_json(f"{controller_http}/v1/missions/mission-piper-smoke-001")[1]).get("status")
                in {"Completed", "Failed", "Cancelled"}
                else None
            ),
            timeout_s=45.0,
        )
        assert smoke_final["status"] == "Completed", f"Phase 2 expected Completed, got {smoke_final}"
        _, adapter_state = _http_json(f"{adapter_http}/v1/state")
        assert adapter_state["extras"]["disable_arm_calls"] == 0
        summary["phases"]["phase2_sequential_execution"] = {
            "passed": True,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "mission_status": smoke_final["status"],
            "tasks_completed": [t["task_id"] for t in smoke_final.get("tasks", []) if t.get("status") == "Completed"],
            "final_joints_rad": adapter_state["joints_rad"],
            "disable_arm_calls": adapter_state["extras"]["disable_arm_calls"],
        }

        # =====================================================================
        # PHASE 2B: Vision-Guided Grasping + Cartesian IK (mission-piper-vision-pick-smoke.json)
        # =====================================================================
        t0 = time.monotonic()
        vision_plan = json.loads((SCENARIO_DIR / "mission-piper-vision-pick-smoke.json").read_text(encoding="utf-8"))
        code, submit_resp = _http_json(f"{controller_http}/v1/missions", method="POST", payload=vision_plan)
        assert code in (200, 202), f"Phase 2B submit failed: {code} {submit_resp}"

        vision_final = _wait_until(
            "mission-piper-vision-pick-smoke-001 Completed",
            lambda: (
                m
                if (m := _http_json(f"{controller_http}/v1/missions/mission-piper-vision-pick-smoke-001")[1]).get("status")
                in {"Completed", "Failed", "Cancelled"}
                else None
            ),
            timeout_s=45.0,
        )
        assert vision_final["status"] == "Completed", f"Phase 2B expected Completed, got {vision_final}"
        _, vision_status = _http_json(f"{adapter_http}/v1/vision/status")
        last_loc = vision_status.get("last_localization")
        assert isinstance(last_loc, dict) and last_loc.get("target_object") == "red cube"
        p_base = last_loc["p_base_m"]
        assert abs(p_base[0] - 0.33) < 0.005 and abs(p_base[1] - 0.10) < 0.005 and abs(p_base[2] - 0.075) < 0.005
        _, state_after_vision = _http_json(f"{adapter_http}/v1/state")
        assert state_after_vision["extras"]["disable_arm_calls"] == 0
        summary["phases"]["phase2b_vision_guided_grasp"] = {
            "passed": True,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "mission_status": vision_final["status"],
            "tasks_completed": [t["task_id"] for t in vision_final.get("tasks", []) if t.get("status") == "Completed"],
            "localized_p_base_m": p_base,
            "disable_arm_calls": state_after_vision["extras"]["disable_arm_calls"],
        }

        # =====================================================================
        # PHASE 3: Mid-Motion Cancel / SafetyStop -> HOLD (NO DisableArm)
        # =====================================================================
        t0 = time.monotonic()
        cancel_plan = json.loads((SCENARIO_DIR / "mission-piper-cancel-test.json").read_text(encoding="utf-8"))
        code, submit_resp = _http_json(f"{controller_http}/v1/missions", method="POST", payload=cancel_plan)
        assert code in (200, 202), f"Phase 3 submit failed: {code} {submit_resp}"

        # Wait until PiPER is actively moving mid-trajectory
        running_state = _wait_until(
            "piper_arm_adapter actively moving in mission-piper-cancel-001",
            lambda: (
                s
                if (s := _http_json(f"{adapter_http}/v1/state")[1]).get("moving") is True
                and isinstance(s.get("active_execution"), dict)
                and s["active_execution"].get("state") == "RUNNING"
                else None
            ),
            timeout_s=15.0,
            interval_s=0.05,
        )
        attempt_id = running_state["active_execution"]["attempt_id"]

        # Issue Controller Mission Cancel -> triggers SafetyStop + Cancel command to Node
        code, cancel_http = _http_json(
            f"{controller_http}/v1/missions/mission-piper-cancel-001/cancel",
            method="POST",
            payload={},
        )
        assert code in (200, 202), f"Phase 3 cancel failed: {code} {cancel_http}"

        cancel_final = _wait_until(
            "mission-piper-cancel-001 Cancelled after StopConfirmed",
            lambda: (
                m
                if (m := _http_json(f"{controller_http}/v1/missions/mission-piper-cancel-001")[1]).get("status")
                == "Cancelled"
                else None
            ),
            timeout_s=20.0,
        )

        _, safety_stop_view = _http_json(f"{controller_http}/v1/executions/{attempt_id}/safety-stop")
        _, state_after_cancel = _http_json(f"{adapter_http}/v1/state")
        _, safe_obs_after_cancel = _http_json(f"{adapter_http}/v1/executions/safe-state")

        assert state_after_cancel["enabled"] is True, "CRITICAL: Arm must stay ENABLED (holding torque) on Cancel!"
        assert state_after_cancel["holding"] is True, "CRITICAL: Arm must be in HOLD state after Cancel!"
        assert state_after_cancel["moving"] is False, "Arm must be stationary after Cancel!"
        assert state_after_cancel["safe_state"]["stopped_and_safe"] is True
        assert state_after_cancel["extras"]["hold_stop_calls"] >= 1
        assert state_after_cancel["extras"]["disable_arm_calls"] == 0, "CRITICAL: DisableArm MUST NEVER be called on Cancel!"

        stop_phase = (
            safety_stop_view.get("purpose", {}).get("record", {}).get("phase")
            if isinstance(safety_stop_view, dict)
            else None
        )
        assert stop_phase in {"stop_confirmed", "group_stopped", "continuation_prepared"}, (
            f"Expected Controller SafetyStop confirmed, got {safety_stop_view}"
        )

        summary["phases"]["phase3_mid_motion_cancel_safety_stop"] = {
            "passed": True,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "mission_status": cancel_final["status"],
            "attempt_id": attempt_id,
            "controller_safety_stop_phase": stop_phase,
            "arm_enabled_torque_held": state_after_cancel["enabled"] and state_after_cancel["holding"],
            "hold_stop_calls": state_after_cancel["extras"]["hold_stop_calls"],
            "disable_arm_calls": state_after_cancel["extras"]["disable_arm_calls"],
            "safe_state_observations_count": len(safe_obs_after_cancel.get("observations", [])),
        }

        # =====================================================================
        # PHASE 4: Fail-Closed Out-of-Bounds Rejection (Zero Motion)
        # =====================================================================
        t0 = time.monotonic()
        _, before_oob_state = _http_json(f"{adapter_http}/v1/state")
        joints_before_oob = before_oob_state["joints_rad"]

        oob_plan = json.loads((SCENARIO_DIR / "mission-piper-oob-reject.json").read_text(encoding="utf-8"))
        code, submit_resp = _http_json(f"{controller_http}/v1/missions", method="POST", payload=oob_plan)
        assert code in (200, 202), f"Phase 4 submit failed: {code} {submit_resp}"

        oob_final = _wait_until(
            "mission-piper-oob-001 Failed (fail-closed rejection)",
            lambda: (
                m
                if (m := _http_json(f"{controller_http}/v1/missions/mission-piper-oob-001")[1]).get("status")
                in {"Completed", "Failed", "Cancelled"}
                else None
            ),
            timeout_s=20.0,
        )
        assert oob_final["status"] == "Failed", f"Phase 4 expected Failed on OOB target, got {oob_final}"
        _, after_oob_state = _http_json(f"{adapter_http}/v1/state")
        assert after_oob_state["joints_rad"] == joints_before_oob, "CRITICAL: OOB command must NOT move joints!"

        summary["phases"]["phase4_oob_fail_closed_rejection"] = {
            "passed": True,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "mission_status": oob_final["status"],
            "joints_unchanged": after_oob_state["joints_rad"] == joints_before_oob,
            "disable_arm_calls": after_oob_state["extras"]["disable_arm_calls"],
        }

        # =====================================================================
        # PHASE 5: roboguide-node Restart & Reconnect + Post-Reconnect Mission
        # =====================================================================
        t0 = time.monotonic()
        _terminate_process(node_proc)
        node_proc = None
        time.sleep(0.5)

        # Restart roboguide-node with same durable state directory
        node_proc = subprocess.Popen(
            [str(node_bin), str(node_toml_path)],
            cwd=str(tmp_dir),
            env=env,
            stdout=node_log,
            stderr=subprocess.STDOUT,
        )

        _wait_until("piper-arm-01 reconnected & READY after node restart", _check_registered, timeout_s=20.0)

        reconnect_plan = {
            "schema_version": "roboguide.mission-plan/v0.3",
            "mission": {
                "id": "mission-piper-reconnect-001",
                "objective": "Verify post-reconnect execution on PiPER node after restart",
            },
            "contexts": [
                {
                    "id": "piper-reconnect-context",
                    "roles": [{"id": "manipulator", "actor": "piper-arm"}],
                    "relations": [],
                }
            ],
            "tasks": [
                {
                    "id": "post-reconnect-ready",
                    "description": "Move PiPER arm safely to ready pose after node reconnect",
                    "context_id": "piper-reconnect-context",
                    "depends_on": [],
                    "roles": [
                        {
                            "id": "arm-home",
                            "actor": "piper-arm",
                            "capability": "transport",
                            "contract": {"namespace": "manipulation", "name": "home", "version": "v1"},
                            "resource_kind": "space",
                            "context_role": "manipulator",
                            "resource_scope": "task",
                            "execution": {
                                "capability_contract": {
                                    "namespace": "manipulation",
                                    "name": "home",
                                    "version": "v1",
                                },
                                "parameters": {"pose": "ready", "speed_percent": 15},
                            },
                        }
                    ],
                }
            ],
        }
        code, submit_resp = _http_json(f"{controller_http}/v1/missions", method="POST", payload=reconnect_plan)
        assert code in (200, 202), f"Phase 5 submit failed: {code} {submit_resp}"

        reconnect_final = _wait_until(
            "mission-piper-reconnect-001 Completed",
            lambda: (
                m
                if (m := _http_json(f"{controller_http}/v1/missions/mission-piper-reconnect-001")[1]).get("status")
                in {"Completed", "Failed", "Cancelled"}
                else None
            ),
            timeout_s=25.0,
        )
        assert reconnect_final["status"] == "Completed", f"Phase 5 expected Completed, got {reconnect_final}"
        _, final_state = _http_json(f"{adapter_http}/v1/state")
        assert final_state["extras"]["disable_arm_calls"] == 0

        summary["phases"]["phase5_node_reconnect_and_resume"] = {
            "passed": True,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "mission_status": reconnect_final["status"],
            "final_joints_rad": final_state["joints_rad"],
            "total_hold_stop_calls": final_state["extras"]["hold_stop_calls"],
            "total_disable_arm_calls": final_state["extras"]["disable_arm_calls"],
        }
        summary["all_passed"] = True
        return summary
    except Exception:
        print("=== E2E FAILURE DIAGNOSTICS ===", file=sys.stderr)
        print("--- piper-adapter.log ---", file=sys.stderr)
        print(_tail_file(adapter_log_path), file=sys.stderr)
        print("--- integration-server.log ---", file=sys.stderr)
        print(_tail_file(server_log_path), file=sys.stderr)
        print("--- roboguide-node.log ---", file=sys.stderr)
        print(_tail_file(node_log_path), file=sys.stderr)
        raise
    finally:
        _terminate_process(node_proc)
        _terminate_process(server_proc)
        _terminate_process(adapter_proc)
        if not keep_temp:
            try:
                tmp_ctx.cleanup()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run isolated local Mock E2E for AgileX PiPER + RoboGuide.")
    parser.add_argument("--server-bin", type=Path, default=None, help="Path to integration-server binary.")
    parser.add_argument("--node-bin", type=Path, default=None, help="Path to roboguide-node binary.")
    parser.add_argument("--keep-temp", action="store_true", help="Keep temporary logs/state directory after exit.")
    args = parser.parse_args(argv)

    server_bin = _resolve_binary("integration-server", args.server_bin)
    node_bin = _resolve_binary("roboguide-node", args.node_bin)
    result = run_e2e(server_bin=server_bin, node_bin=node_bin, keep_temp=args.keep_temp)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
