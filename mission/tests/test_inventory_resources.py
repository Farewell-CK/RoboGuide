"""Check exclusive and quantitative Controller inventory shapes at the MI boundary."""

import pytest
from mission.contract_values import MISSION_PLAN_CAPACITY_VERSION, MissionPlanError
from mission.controller import InventoryResource, InventorySnapshot, MissionControllerError
from mission.models import JSONObject
from mission.role import ResourceRequirement
from test_workbench import inventory, node

BASE: JSONObject = {"resource_id": "pool", "kind": "compute", "capacity": 8}
POOL: JSONObject = {**BASE, "allocation_mode": "divisible", "resource_class": "gpu.mib"}


def test_mixed_inventory_round_trip_and_demand_isolation() -> None:
    """Match one reachable Node and pool with the original capacity, mode and unit class."""
    legacy: JSONObject = {**BASE, "capacity": 1}
    raw = inventory({**node("cpu"), "resources": [legacy]}, {**node("gpu"), "resources": [POOL]})
    snapshot = InventorySnapshot.from_json(raw)
    match = snapshot.supports_requirement
    assert snapshot.to_json() == raw
    assert snapshot.nodes[0].resources == (InventoryResource("pool", "compute", 1),)
    assert match("compute", "compute.infer@v1", (("compute", 1),))
    assert not match("compute", "compute.infer@v1", (("compute", 2),))
    assert match("compute", "compute.infer@v1", (("compute", 8, "divisible", "gpu.mib"),))
    assert not match("compute", "compute.infer@v1", (("compute", 9, "divisible", "gpu.mib"),))
    assert not match("compute", "compute.infer@v1", (("compute", 1, "divisible", "cpu.ms"),))
    assert not match(
        "compute", "compute.infer@v1", (("compute", 1), ("compute", 1, "divisible", "gpu.mib"))
    )
    unit = "x" * 128
    assert InventoryResource.from_json({**POOL, "resource_class": unit}).resource_class == unit


@pytest.mark.parametrize(
    "bad",
    [
        {**BASE, "allocation_mode": "divisible"},
        {**BASE, "resource_class": "gpu.mib"},
        {**POOL, "resource_class": ""},
        {**POOL, "resource_class": "  "},
        {**POOL, "resource_class": "x" * 129},
        {**POOL, "resource_class": None},
        {**POOL, "kind": "time"},
        {**POOL, "allocation_mode": "exclusive"},
        {**POOL, "unknown": 1},
    ],
)
def test_malformed_pool_rejects_complete_inventory(bad: JSONObject) -> None:
    """A malformed pool must not become exclusive or produce a partial inventory."""
    with pytest.raises(MissionControllerError):
        InventorySnapshot.from_json(inventory(node("good"), {**node("bad"), "resources": [bad]}))


def test_resource_class_limit_matches_controller_utf8_bytes() -> None:
    """Both readers retain a 128-byte unit class and reject longer or non-UTF-8 identities."""
    limit = "\u7b97" * 42 + "ab"
    demand: JSONObject = {"kind": "compute", "units": 1, "allocation_mode": "divisible"}
    resource = InventoryResource.from_json({**POOL, "resource_class": limit})
    role = ResourceRequirement.from_json(
        {**demand, "resource_class": limit}, "resource", MISSION_PLAN_CAPACITY_VERSION
    )
    assert resource.resource_class == role.resource_class == limit
    for invalid in (limit + "x", "\ud800"):
        with pytest.raises(MissionControllerError):
            InventoryResource.from_json({**POOL, "resource_class": invalid})
        with pytest.raises(MissionPlanError):
            ResourceRequirement.from_json(
                {**demand, "resource_class": invalid}, "resource", MISSION_PLAN_CAPACITY_VERSION
            )
