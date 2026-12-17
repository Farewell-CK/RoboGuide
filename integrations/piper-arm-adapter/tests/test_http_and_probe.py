"""HTTP workflow server tests for the thin RoboGuide PiPER adapter."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from piper_arm_adapter.adapter import PiperAdapter
from piper_arm_adapter.http_service import PiperHttpServer
from piper_workbench.backends import MockPiperBackend
from piper_workbench.poses import PoseLibrary
from piper_workbench.safety import SafetyConfig, SafetyGuard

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


def test_http_endpoints_and_safe_disable_confirmation() -> None:
    cfg = SafetyConfig(stop_settle_duration_s=0.05)
    guard = SafetyGuard(config=cfg)
    poses = PoseLibrary.from_yaml(POSES_YAML, guard)
    backend = MockPiperBackend(
        initial_joints_rad=poses.get("rest").joints_rad,
        safety_config=cfg,
        full_speed_rad_s=10.0,
    )
    adapter = PiperAdapter(backend=backend, safety_guard=guard, poses=poses)
    adapter.start()
    server = PiperHttpServer(("127.0.0.1", 0), adapter)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        code, health = _http_json(f"{base}/v1/health")
        assert code == 200 and health["state"] == "ONLINE"

        code, state = _http_json(f"{base}/v1/state")
        assert code == 200
        assert state["safe_state"]["stopped_and_safe"] is True
        assert state["safety_policy"]["max_speed_percent"] == 20
        assert "joint1" in state["joints_rad"]

        code, ready = _http_json(f"{base}/v1/capabilities/manipulation.pick_and_place@v1")
        assert code == 200 and ready["state"] == "READY"

        code, pose_doc = _http_json(f"{base}/v1/poses")
        assert code == 200 and "pick" in pose_doc["poses"]

        # Safe disable without explicit confirmation must be rejected (422)
        code, err = _http_json(f"{base}/v1/safe-disable", method="POST", payload={})
        assert code == 422
        assert err["code"] == "DISABLE_CONFIRMATION_REQUIRED"
        assert backend.disable_arm_calls == 0

        # Safe disable with explicit confirmation at rest succeeds (200)
        code, ok = _http_json(
            f"{base}/v1/safe-disable",
            method="POST",
            payload={"confirm_safe_disable": True, "park_first": False},
        )
        assert code == 200 and ok["disabled"] is True
        assert backend.disable_arm_calls == 1
    finally:
        server.shutdown()
        server.server_close()
        adapter.stop()
