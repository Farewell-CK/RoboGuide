# /// script
# dependencies = ["mujoco==3.3.7"]
# ///
"""Integrate one supply cart crossing in the three-lane hospital fixture."""

import json
import math
import sys
import time
from pathlib import Path

import mujoco


def simulate(attempt: str, passage: str, access: str) -> dict:
    """Report one measured refusal or the final released supply tote pose."""
    model = mujoco.MjModel.from_xml_path(str(Path(__file__).with_name("hospital.xml")))
    data = mujoco.MjData(model)
    weld = model.equality("trolley_load").id
    if not data.eq_active[weld]:
        raise RuntimeError("tote detached before start")
    restricted = {"open": (), "staff": ("staff_gate",), "both": ("staff_gate", "supply_gate")}[
        access
    ]
    if passage not in {"staff_gate", "supply_gate", "service_gate"}:
        raise ValueError("undeclared crossing")
    lane = float(model.site(passage).pos[0])
    path = []

    def drive(x: float, y: float) -> None:
        """Settle at one waypoint and keep the actual centerline samples."""
        data.ctrl[:] = [x, y]
        for _ in range(40):
            mujoco.mj_step(model, data, nstep=20)
            path.append([float(data.time), *data.qpos[:2].tolist()])
        if math.dist(data.qpos[:2], (x, y)) > 0.02:
            raise RuntimeError("missed waypoint")

    drive(lane, 0)
    drive(lane, 1.55)
    if passage in restricted and data.eq_active[weld]:
        start = data.qpos[:2].copy()
        tick = data.time
        drive(lane, 1.55)
        return dict(
            state="FAILED",
            path=path,
            refusal_receipt=dict(
                attempt_id=attempt,
                door_id=passage,
                cargo_loaded=bool(data.eq_active[weld]),
                refusal="ACCESS_REFUSED",
                stop_span_seconds=round(float(data.time - tick), 6),
                stop_displacement_m=math.dist(start, data.qpos[:2]),
                robot_speed_mps=math.hypot(*data.qvel[:2]),
                unix_ns=time.time_ns(),
            ),
        )
    drive(lane, 4)
    drive(0, 4)
    data.eq_active[weld] = False
    drive(0.7, 4)
    mujoco.mj_step(model, data, nstep=800)
    distance = math.dist(data.body("tote").xpos[:2], model.site("ward").pos[:2])
    speed = math.hypot(*data.qvel[2:5])
    delivered = not data.eq_active[weld] and distance <= 0.35 and speed <= 0.01
    return dict(
        state="SUCCEEDED" if delivered else "FAILED",
        path=path,
        box_settled=dict(
            attempt_id=attempt,
            distance_to_loading_m=distance,
            box_speed_mps=speed,
            weld_active=bool(data.eq_active[weld]),
        ),
    )


if __name__ == "__main__":
    print(json.dumps(simulate(*sys.argv[1:])))
