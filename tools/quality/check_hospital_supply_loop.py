"""Validate scoped retrieval, aggregation and review on a three-route MuJoCo supply run."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import check_crate_experience_loop as delivery
import check_embodied_memory_loop as gate
from mission.approval import ApprovalPolicy
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.controller import HttpMissionController
from mission.embodied_evidence import FAILURE_EPISODE_V2_SCHEMA, PASSAGE_STATE_SCHEMA
from mission.failure_index import FailureDeadline
from mission.grounding_context import GroundingContextSnapshot
from mission.grounding_reader import HttpMissionGroundingReader
from mission.intent import GroundedIntent
from mission.memory_briefing import build_memory_briefing
from mission.models import MissionPlan
from mission.passage_planning import PassageScope, PassageTask, select_passage_route
from mission.request_engine import MissionRequestEngine
from mission.request_record import MissionRequestLifecycle
from mission.request_store import MissionRequestStore
from robonix_task.embodied_memory import SCOPED_FAILURE_PROVIDER_ID

ASSETS = gate.REPO_ROOT / "scenarios/hospital-supply-loop-v0.1"
SCOPE = PassageScope(PassageTask("object.relocate@v1", "wheeled", True), "stores", "ward")
INSTRUCTION = "Deliver the supply tote to the ward receiving bay in one trip."


class SupplyPlanner(gate._DeterministicPlanner):
    """Route an already loaded supply cart using only the frozen evidence."""

    def __init__(self, carrier: str) -> None:
        """Use the shift assignment for the transport resource."""
        self.carrier = carrier

    def plan(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot | None = None,
    ) -> MissionPlan:
        """Select the shortest applicable crossing between the two declared endpoints."""
        assert grounding_context
        route = select_passage_route(
            grounding_context, SCOPE.task, origin=SCOPE.origin, destination=SCOPE.destination
        )
        return gate._single_task_plan(
            mission_id,
            grounded_intent.objective,
            self.carrier,
            {"namespace": "object", "name": "relocate", "version": "v1"},
            {"route_id": route.via_passages[0]},
            resource_class=f"{self.carrier}.slots/v1",
        )


def reader_for(
    run: delivery.DeliveryCluster, *, indexed: bool, deadlines: tuple[FailureDeadline, ...] = ()
) -> HttpMissionGroundingReader:
    """Use identical endpoints, admission, state and I/O bounds in both arms."""
    return HttpMissionGroundingReader(
        run.ctrl,
        run.art,
        5,
        32,
        32,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        admitted_memory_content_schemas=frozenset({FAILURE_EPISODE_V2_SCHEMA}),
        admitted_memory_providers=frozenset({SCOPED_FAILURE_PROVIDER_ID}),
        expected_world_digest=run.world["digest"],
        scene_topology_path=ASSETS / "scene-topology.json",
        passage_scope=SCOPE if indexed else None,
        failure_deadlines=deadlines,
    )


def seed_noise(run: delivery.DeliveryCluster, count: int, scene: str) -> None:
    """Publish labelled synthetic lookalikes separately from measured executions."""
    for i in range(count):
        attempt = f"synthetic-{scene}-{i}"
        run.stores["carrier-a"].distill_attempt_failure(
            dict(
                attempt_id=attempt,
                invocation=dict(
                    mission_id=attempt,
                    task_id="fixture",
                    operation="object.relocate@v1",
                    parameters={"route_id": "staff_gate"},
                ),
            ),
            dict(
                attempt_id=attempt,
                door_id="staff_gate",
                refusal="ACCESS_REFUSED",
                cargo_loaded=True,
                stop_span_seconds=4,
                robot_speed_mps=0,
                stop_displacement_m=0,
                unix_ns=time.time_ns(),
            ),
            scene_id=scene,
            world_digest=run.world["digest"],
            robot_kind="wheeled",
            region_id="stores",
        )


def wait_catalog(run: delivery.DeliveryCluster, count: int) -> list[dict[str, Any]]:
    """Observe actual Node publication before each comparison."""
    response = gate._await_condition(
        lambda: run.get(run.art + "/v1/memories"),
        lambda r: len(r["memories"]) == count,
        run.children,
        label=f"{count} memory records",
        timeout=300,
    )
    return cast(list[dict[str, Any]], response["memories"])


def refresh(reader: HttpMissionGroundingReader) -> list[dict[str, Any]]:
    """Record each independent indexing batch including cold acquisition costs."""
    batches = []
    for _ in range(20):
        metrics = reader.refresh_failure_index()
        batches.append(asdict(metrics))
        if not metrics.pending_candidates:
            return batches
    raise RuntimeError("index refresh incomplete")


def trip(
    root: Path,
    run: delivery.DeliveryCluster,
    reader: HttpMissionGroundingReader,
    name: str,
    carrier: str,
    route: str | None,
    delivered: bool | None,
) -> dict[str, Any]:
    """Check one request, its exact execution binding, and the measured local result."""
    config = json.loads(
        (ASSETS / "capability-catalog.json")
        .read_text()
        .replace("embodied.slots/v1", f"{carrier}.slots/v1")
    )
    planner = SupplyPlanner(carrier)
    engine = MissionRequestEngine(
        approval_policy=ApprovalPolicy(rules=()),
        store=MissionRequestStore(root / f"{name}.sqlite"),
        interpreter=planner,
        planner=planner,
        controller=HttpMissionController(run.ctrl, timeout_seconds=10),
        capability_catalog=CanonicalCapabilityCatalog.from_json(config),
        grounding_reader=reader,
    )
    offset = len(run.executions)
    record = engine.create(INSTRUCTION)
    snap = record.grounding_context
    assert snap and reader.last_metrics.request_id == record.request_id
    row: dict[str, Any] = dict(
        name=name,
        request_id=record.request_id,
        lifecycle=record.lifecycle.value,
        issues=record.issues,
        metrics=asdict(reader.last_metrics),
        snapshot=snap.to_json(),
        briefing=build_memory_briefing(snap).to_json(),
        route=None,
        delivered=None,
    )
    if route is None:
        assert record.lifecycle is MissionRequestLifecycle.BLOCKED
        assert record.issues == ("passage_evidence_incomplete",)
        assert len(run.executions) == offset and record.submission_evidence is None
    else:
        assert record.lifecycle is MissionRequestLifecycle.ACCEPTED, (
            record.lifecycle,
            record.issues,
        )
        url = run.ctrl + f"/v1/missions/{record.mission_id}"
        mission = gate._await_condition(
            lambda: run.get(url),
            lambda m: m["status"] in {"Failed", "Completed"},
            run.children,
            label=name,
        )
        (attempt,) = run.get(url + "/execution-attempts")["attempts"]
        (event,) = run.executions[offset:]
        assert carrier == attempt["node_id"] == event["node"]
        assert (
            attempt["mission_id"]
            == event["request"]["invocation"]["mission_id"]
            == record.mission_id
        )
        assert attempt["task_id"] == event["request"]["invocation"]["task_id"]
        assert attempt["execution_id"] == event["request"]["attempt_id"]
        assert attempt["status"] == mission["status"] == ("Completed" if delivered else "Failed")
        assert event["route"] == route
        terminal = event["terminal"]
        if delivered:
            box = terminal["box_settled"]
            assert box["attempt_id"] == attempt["execution_id"] and not box["weld_active"]
            assert box["distance_to_loading_m"] <= 0.35 and box["box_speed_mps"] <= 0.01
        else:
            refusal = terminal["refusal_receipt"]
            assert refusal["attempt_id"] == attempt["execution_id"] and refusal["door_id"] == route
            assert refusal["cargo_loaded"] and refusal["refusal"] == "ACCESS_REFUSED"
            assert refusal["stop_span_seconds"] >= 4 and refusal["stop_displacement_m"] <= 0.01
            assert refusal["robot_speed_mps"] <= 0.01
        row.update(
            route=event["route"],
            delivered=mission["status"] == "Completed",
            attempt=attempt,
            event=event,
        )
    (root / f"{name}.json").write_text(json.dumps(row, indent=2))
    print(name, row["route"], row["delivered"], reader.last_metrics.body_requests, flush=True)
    return row


def exercise(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Run independent controls and bind each recovery to its exact historical cause."""
    with delivery.delivery_cluster(
        root / "runtime",
        args,
        assets=ASSETS,
        model="hospital.xml",
        scene="hospital-north",
        origin="stores",
        passage="staff_gate",
    ) as run:
        run.world["restriction"] = "staff"
        baseline = reader_for(run, indexed=False)
        first = trip(root, run, baseline, "initial", "carrier-a", "staff_gate", False)
        (manifest,) = wait_catalog(run, 1)
        digest = manifest["artifact"]["content_digest"]
        assert manifest["source_execution_id"] == first["attempt"]["execution_id"]
        with run.opener.open(run.art + "/v1/artifacts/" + digest[7:], timeout=5) as response:
            raw = response.read()
        assert "sha256:" + hashlib.sha256(raw).hexdigest() == digest
        content = json.loads(raw)
        assert (
            content["scene_id"] == run.world["scene"]
            and content["world_digest"] == run.world["digest"]
        )
        assert (
            content["physical_stop_verified"]
            and content["source_execution_id"] == manifest["source_execution_id"]
        )
        (root / "original.json").write_bytes(raw)
        seed_noise(run, 99, "hospital-south")
        catalog = wait_catalog(run, 100)
        print("published 100", flush=True)
        cold = trip(root, run, baseline, "unindexed", "carrier-b", None, None)
        assert 32 <= cold["metrics"]["body_requests"] <= 64
        now = time.time_ns() // 1_000_000
        rule = FailureDeadline(digest, now + 86400000, now + 172800000)
        reader = reader_for(run, indexed=True, deadlines=(rule,))
        cold_cost = refresh(reader)
        assert catalog == wait_catalog(run, 100)
        hit = trip(root, run, reader, "indexed", "carrier-b", "supply_gate", True)
        assert (
            hit["metrics"]["body_requests"] == 1
            and hit["metrics"]["excluded_candidates_count"] == 99
        )
        assert hit["snapshot"]["memory_evidence"][0]["artifact"]["content_digest"] == digest
        phases = []
        for ts, expected in [(rule.review_at_ms, "needs_review"), (rule.expires_at_ms, "expired")]:
            snap = reader.capture(expected, (), ts)
            (summary,) = build_memory_briefing(snap).failure_summaries.values()
            assert isinstance(summary, dict) and summary["phase"] == expected
            phases.append(summary)
        run.world["restriction"] = "open"
        run.stores["carrier-a"].record_passage_observation(
            passage_id="staff_gate",
            status="open",
            reason="restriction_cleared",
            artifact_digest=digest,
            publish_memory=False,
        )
        gate._await_condition(
            lambda: run.get(run.ctrl + "/v1/state/records?object_class=world"),
            lambda r: any(
                x["value"]["value"].get("artifact_digest") == digest and not x["stale"]
                for x in r["records"]
            ),
            run.children,
            label="bound recovery",
        )
        cleared = trip(root, run, reader, "cleared", "carrier-b", "staff_gate", True)
        assert next(iter(cleared["briefing"]["failure_summaries"].values()))["superseded"]
        run.world["restriction"] = "both"
        seed_noise(run, 40, "hospital-north")
        wait_catalog(run, 140)
        update_cost = refresh(reader)
        second = trip(root, run, reader, "new_refusal", "carrier-b", "supply_gate", False)
        assert (
            second["metrics"]["grouped_candidates"] == 39
            and second["metrics"]["body_requests"] == 2
        )
        assert sorted(
            s["receipt_count"] for s in second["briefing"]["failure_summaries"].values()
        ) == [1, 40]
        wait_catalog(run, 141)
        final = trip(root, run, reader, "third_route", "carrier-a", "service_gate", True)
        assert final["metrics"]["body_requests"] == 3
        assert any(
            m["source_execution_id"] == second["attempt"]["execution_id"]
            for m in final["snapshot"]["memory_evidence"]
        )
        assert len(run.executions) == 5
        return dict(
            scene=run.world["scene"],
            instruction=INSTRUCTION,
            review_clock_probes=phases,
            cold_index_batches=cold_cost,
            incremental_batches=update_cost,
            cases=[
                {k: v for k, v in row.items() if k not in {"snapshot", "event", "briefing"}}
                for row in (first, cold, hit, cleared, second, final)
            ],
        )


def main() -> None:
    """Allocate only new evidence and run loopback software processes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    for key, name in [("controller", "integration-server"), ("node", "roboguide-node")]:
        parser.add_argument(
            f"--{key}-bin", type=Path, default=gate.REPO_ROOT / "target/debug" / name
        )
    args = parser.parse_args()
    args.controller_bin = args.controller_bin.resolve()
    args.node_bin = args.node_bin.resolve()
    root = (
        args.output_dir.absolute()
        if args.output_dir
        else Path(tempfile.mkdtemp(prefix="rg-supply-"))
    )
    gate._prepare_output_dir(root)
    gate._ensure_loopback_no_proxy()
    print(root, flush=True)
    report = exercise(root, args)
    (root / "gate-result.json").write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
