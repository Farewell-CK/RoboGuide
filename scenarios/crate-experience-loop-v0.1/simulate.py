# /// script
# dependencies = ["mujoco==3.3.7"]
# ///
"""Execute a single loaded trip and emit measured terminal evidence from MuJoCo."""

import json
import math
import sys
import time
from pathlib import Path

import mujoco


def initial_state(empty: bool = False) -> tuple[mujoco.MjModel, mujoco.MjData]:
    """Initialize the warehouse, optionally leaving the load detached for a planning probe."""
    model = mujoco.MjModel.from_xml_path(str(Path(__file__).with_name("warehouse.xml")))
    data = mujoco.MjData(model)
    if empty:
        data.eq_active[model.equality("load").id] = False
        data.qpos[2:5] = [-1, 0, 0.1]
    mujoco.mj_forward(model, data)
    return model, data


def simulate(attempt: str, passage: str, restricted: bool) -> dict:
    """Move to the selected apron and measure refusal or released crate settlement."""
    model, data = initial_state()
    if not data.eq_active[model.equality("load").id]:
        raise RuntimeError("crate is detached at dispatch")
    if passage not in {"near_door", "far_door"}:
        raise ValueError("unknown door")
    lane = model.site(passage).pos[1]

    def drive(x: float, y: float) -> None:
        """Integrate closed-loop position control until the waypoint settles."""
        data.ctrl[:] = [x, y]
        mujoco.mj_step(model, data, nstep=800)
        if math.dist(data.qpos[:2], [x, y]) > 0.02:
            raise RuntimeError("carrier missed waypoint")

    drive(0, lane)
    drive(1.25, lane)
    if restricted and passage == "near_door" and data.eq_active[0]:
        start = data.qpos[:2].copy()
        mujoco.mj_step(model, data, nstep=800)
        return {
            "state": "FAILED",
            "refusal_receipt": {
                "attempt_id": attempt,
                "door_id": passage,
                "refusal": "LOADED_CRATE_REFUSED",
                "crate_welded": bool(data.eq_active[0]),
                "stop_span_seconds": 4,
                "stop_displacement_m": math.dist(start, data.qpos[:2]),
                "robot_speed_mps": math.hypot(*data.qvel[:2]),
                "unix_ns": time.time_ns(),
            },
        }
    drive(3, lane)
    drive(3, 0)
    data.eq_active[0] = 0
    drive(3, -0.6)
    mujoco.mj_step(model, data, nstep=800)
    box = data.body("crate").xpos.tolist()
    distance = math.dist(box[:2], model.site("loading").pos[:2])
    speed = math.hypot(*data.qvel[2:5])
    delivered = not data.eq_active[0] and distance <= 0.35 and speed <= 0.01
    return {
        "state": "SUCCEEDED" if delivered else "FAILED",
        "detail": "delivery measured",
        "box_settled": {
            "attempt_id": attempt,
            "box_position": box,
            "distance_to_loading_m": distance,
            "box_speed_mps": speed,
            "weld_active": bool(data.eq_active[0]),
        },
    }


if __name__ == "__main__":
    if sys.argv[1] == "--observe-load":
        model, data = initial_state(empty=sys.argv[2] == "empty")
        print(json.dumps({"cargo_loaded": bool(data.eq_active[model.equality("load").id])}))
    else:
        print(json.dumps(simulate(sys.argv[1], sys.argv[2], sys.argv[3] == "restricted")))
