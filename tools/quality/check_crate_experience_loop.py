"""Exercise conditional crate experience through two Nodes, a Controller and MuJoCo."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import check_embodied_memory_loop as gate
from mission.approval import ApprovalPolicy
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.controller import HttpMissionController
from mission.embodied_evidence import (
    FAILURE_EPISODE_SCHEMA,
    FAILURE_EPISODE_V2_SCHEMA,
    PASSAGE_STATE_SCHEMA,
)
from mission.grounding_context import GroundingContextSnapshot
from mission.grounding_reader import HttpMissionGroundingReader, UrllibGroundingJsonTransport
from mission.intent import GroundedIntent
from mission.memory_briefing import build_memory_briefing
from mission.models import MissionPlan
from mission.passage_planning import PassageTask, select_passage_route
from mission.request_engine import MissionRequestEngine
from mission.request_record import MissionRequestLifecycle
from mission.request_store import MissionRequestStore
from robonix_task.embodied_memory import (
    SCOPED_FAILURE_PROVIDER_ID,
    EmbodiedMemoryStore,
)

ASSETS = gate.REPO_ROOT / "scenarios/crate-experience-loop-v0.1"
INSTRUCTION = "Deliver the crate to the loading area on the first trip."


class CarrierPlanner(gate._DeterministicPlanner):
    """Select the shortest eligible route from this trip and its full verified snapshot."""

    def __init__(self, carrier: str, *, cargo_loaded: bool | None) -> None:
        """Bind the deployment-assigned carrier for this shift."""
        self.carrier = carrier
        self.task = PassageTask("object.relocate@v1", "wheeled", cargo_loaded)

    def plan(
        self,
        mission_id: str,
        grounded_intent: GroundedIntent,
        capability_catalog: CanonicalCapabilityCatalog,
        grounding_context: GroundingContextSnapshot | None = None,
    ) -> MissionPlan:
        """Use the full snapshot and this trip's load when selecting the first traversal."""
        assert grounding_context is not None
        route = select_passage_route(
            grounding_context, self.task, origin="pickup", destination="loading"
        )
        return gate._single_task_plan(
            mission_id,
            grounded_intent.objective,
            self.carrier,
            {"namespace": "object", "name": "relocate", "version": "v1"},
            {"route_id": route.via_passages[0]},
            resource_class=f"{self.carrier}.slots/v1",
        )


def observe_load(configuration: str) -> bool:
    """Measure the weld in the same initial MJCF configuration used by the trip worker."""
    raw = subprocess.check_output(
        ["uv", "run", "--script", str(ASSETS / "simulate.py"), "--observe-load", configuration],
        text=True,
        timeout=30,
    )
    observed = json.loads(raw)["cargo_loaded"]
    if not isinstance(observed, bool) or observed != (configuration == "loaded"):
        raise RuntimeError("unexpected initial MuJoCo weld state")
    return observed


def compare_loads(
    root: Path,
    reader: HttpMissionGroundingReader,
    catalog: CanonicalCapabilityCatalog,
    controller: HttpMissionController,
    digest: str,
) -> list[dict[str, Any]]:
    """Hold three drafts against the same A-carrier Artifact before any clearance."""
    probes = []
    for label, expected in (("loaded", "far_door"), ("empty", "near_door"), ("unknown", None)):
        loaded = None if label == "unknown" else observe_load(label)
        planner = CarrierPlanner("carrier-b", cargo_loaded=loaded)
        engine = MissionRequestEngine(
            approval_policy=ApprovalPolicy(rules=()),
            store=MissionRequestStore(root / f"probe-{label}.sqlite"),
            interpreter=planner,
            planner=planner,
            controller=controller,
            capability_catalog=catalog,
            grounding_reader=reader,
        )
        record = engine.create(INSTRUCTION, submission_mode="draft_only")
        assert record.grounding_context is not None
        (memory,) = record.grounding_context.memory_evidence
        assert memory.artifact and memory.artifact["content_digest"] == digest
        assert memory.content is not None and record.submission_evidence is None
        route = None
        if expected is None:
            assert record.lifecycle is MissionRequestLifecycle.BLOCKED and record.plan is None
            assert record.issues == ("passage_conditions_unknown",)
        else:
            assert record.lifecycle is MissionRequestLifecycle.AWAITING_EXECUTION
            assert record.plan is not None
            route = gate._plan_operations_and_params(record.plan)[0][1]["route_id"]
            assert route == expected
        probes.append(
            dict(
                load=label,
                cargo_loaded=loaded,
                source_digest=digest,
                applicability=planner.task.matches(memory.content).value,
                draft_route=route,
                lifecycle=record.lifecycle.value,
                issues=record.issues,
                request_id=record.request_id,
            )
        )
    return probes


class TraceTransport(UrllibGroundingJsonTransport):
    """Record each actual MI body request by digest for isolation assertions."""

    def __init__(self) -> None:
        """Initialize normal read-only HTTP transport and its trace."""
        super().__init__()
        self.body_urls: list[str] = []

    def get_bytes(self, url: str, timeout_seconds: float) -> bytes:
        """Record only Artifact body URLs before performing real transport I/O."""
        if "/v1/artifacts/" in url:
            self.body_urls.append(url)
        return super().get_bytes(url, timeout_seconds)


def execute_trip(
    store: EmbodiedMemoryStore,
    request: dict[str, Any],
    *,
    world: dict[str, Any],
    log: list[dict[str, Any]],
    assets: Path = ASSETS,
    origin: str = "pickup",
) -> dict[str, Any]:
    """Measure the local terminal outcome and pass it directly through product settlement."""
    execute_ns = time.monotonic_ns()
    attempt = request["attempt_id"]
    route = request["invocation"]["parameters"]["route_id"]
    raw = subprocess.check_output(
        [
            "uv",
            "run",
            "--script",
            str(assets / "simulate.py"),
            attempt,
            route,
            world.get("restriction", "restricted" if world["restricted"] else "open"),
        ],
        text=True,
        timeout=12,
    )
    terminal = json.loads(raw)
    terminal["handle"] = attempt
    result = store.settle_delivery_workflow(
        request,
        terminal,
        scene_id=world["scene"],
        world_digest=world["digest"],
        robot_kind="wheeled",
        region_id=origin,
    )
    log.append(
        dict(
            node=store.node_id,
            execute_ns=execute_ns,
            request=request,
            route=route,
            terminal=terminal,
        )
    )
    return result


def stop_child(proc: subprocess.Popen[bytes]) -> None:
    """Drain only the isolated child belonging to this cohort."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@dataclass
class DeliveryCluster:
    """Private processes and evidence channels scoped to one simulation run."""

    ctrl: str
    art: str
    stores: dict[str, EmbodiedMemoryStore]
    world: dict[str, Any]
    executions: list[dict[str, Any]]
    children: list[subprocess.Popen[bytes]]
    get: Callable[[str], Any]
    opener: urllib.request.OpenerDirector


@contextmanager
def delivery_cluster(
    root: Path,
    args: argparse.Namespace,
    *,
    assets: Path,
    model: str,
    scene: str,
    origin: str,
    passage: str,
) -> Iterator[DeliveryCluster]:
    """Start two private delivery Nodes and isolate the local simulation and storage."""
    root.mkdir()
    children: list[subprocess.Popen[bytes]] = []
    executions: list[dict[str, Any]] = []
    grpc_port, http_port, artifact_port = (gate._free_port() for _ in range(3))
    ctrl = f"http://127.0.0.1:{http_port}"
    art = f"http://127.0.0.1:{artifact_port}"
    world: dict[str, Any] = dict(
        scene=scene,
        digest="sha256:" + hashlib.sha256((assets / model).read_bytes()).hexdigest(),
        restricted=True,
    )
    stores = {}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(url: str) -> Any:
        """Read a loopback Controller or catalog document."""
        with opener.open(url, timeout=5) as response:
            return json.load(response)

    with ExitStack() as stack:

        def launch(binary: Path, arguments: list[str], label: str) -> None:
            """Start a private executable and register cleanup immediately."""
            log = stack.enter_context((root / f"{label}.log").open("wb"))
            proc = subprocess.Popen(
                [str(binary), *arguments],
                cwd=root,
                stdout=log,
                stderr=subprocess.STDOUT,
                env={k: v for k, v in os.environ.items() if not k.startswith("ROBOGUIDE_")},
            )
            children.append(proc)
            stack.callback(stop_child, proc)

        launch(
            args.controller_bin,
            [
                f"127.0.0.1:{grpc_port}",
                str(root / "ctrl.sqlite"),
                f"127.0.0.1:{http_port}",
                f"127.0.0.1:{artifact_port}",
                str(root / "cas"),
            ],
            "controller",
        )
        gate._await_condition(
            lambda: get(ctrl + "/readyz"),
            lambda r: r.get("ready") is True,
            children,
            label="controller",
        )
        for node in ["carrier-a", "carrier-b"]:
            state = root / node
            store = EmbodiedMemoryStore(state, node)
            stores[node] = store
            stack.callback(store.close)

            def deliver(
                request: dict[str, Any], current: EmbodiedMemoryStore = store
            ) -> dict[str, Any]:
                """Route the Node invocation to its own local simulation and receipt store."""
                return execute_trip(
                    current, request, world=world, log=executions, assets=assets, origin=origin
                )

            server = gate._make_node_fixture_server(store, {}, [], deliver)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.server_close)
            stack.callback(server.shutdown)
            config = root / f"{node}.toml"
            config.write_text(
                gate._build_node_toml(
                    node_id=node,
                    grpc_port=grpc_port,
                    artifact_origin=art,
                    local_port=server.server_port,
                    state_dir=state,
                    passage_id=passage,
                    delivery_profile=(SCOPED_FAILURE_PROVIDER_ID, FAILURE_EPISODE_V2_SCHEMA),
                )
            )
            launch(args.node_bin, [str(config)], node)
        gate._await_condition(
            lambda: get(ctrl + "/v1/inventory"),
            lambda r: sum(n["liveness"] == "Reachable" for n in r["nodes"]) == 2,
            children,
            label="carriers reachable",
        )
        yield DeliveryCluster(ctrl, art, stores, world, executions, children, get, opener)


def cohort(root: Path, args: argparse.Namespace, isolated: bool) -> list[dict[str, Any]]:
    """Run S1–S3 together or S4 against an independent catalog preserving the first cohort."""
    outcomes = []
    with delivery_cluster(
        root,
        args,
        assets=ASSETS,
        model="warehouse.xml",
        scene="outer-warehouse",
        origin="pickup",
        passage="near_door",
    ) as run:
        ctrl, art, stores, world = run.ctrl, run.art, run.stores, run.world
        executions, children, get, opener = run.executions, run.children, run.get, run.opener
        if isolated:
            synthetic = {
                "attempt_id": "foreign-attempt",
                "invocation": {
                    "mission_id": "foreign-mission",
                    "task_id": "task",
                    "operation": "object.relocate@v1",
                    "parameters": {"route_id": "near_door"},
                },
            }
            stores["carrier-a"].distill_attempt_failure(
                synthetic,
                dict(
                    attempt_id="foreign-attempt",
                    door_id="near_door",
                    refusal="LOADED_CRATE_REFUSED",
                    crate_welded=True,
                    stop_span_seconds=4,
                    robot_speed_mps=0,
                    stop_displacement_m=0,
                    unix_ns=time.time_ns(),
                ),
                scene_id="other-warehouse",
                world_digest=world["digest"],
                robot_kind="wheeled",
                region_id="pickup",
            )
            stores["carrier-b"].record_failure_episode(
                region_id="pickup",
                operation_contract="object.relocate@v1",
                robot_kind="wheeled",
                failure_category="passage_blocked",
                summary="forbidden-fixture-text",
                mission_id="excluded",
                task_id="excluded",
                passage_id="near_door",
            )
        trace = TraceTransport()
        reader = HttpMissionGroundingReader(
            ctrl,
            art,
            5,
            32,
            32,
            transport=trace,
            content_transport=trace,
            admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
            admitted_memory_content_schemas=frozenset(
                {FAILURE_EPISODE_V2_SCHEMA, FAILURE_EPISODE_SCHEMA}
            ),
            admitted_memory_providers=frozenset({SCOPED_FAILURE_PROVIDER_ID}),
            expected_world_digest=world["digest"],
            scene_topology_path=ASSETS / "scene-topology.json",
        )
        source_digest = ""
        for n in [4] if isolated else [1, 2, 3]:
            carrier = "carrier-a" if n == 1 else "carrier-b"
            world["restricted"] = n <= 2
            if n == 3:
                stores["carrier-a"].record_passage_observation(
                    passage_id="near_door",
                    status="open",
                    reason="restriction_cleared",
                    artifact_digest=source_digest,
                    publish_memory=False,
                )
                gate._await_condition(
                    lambda: get(ctrl + "/v1/state/records?object_class=world"),
                    lambda r, digest=source_digest: any(
                        x["value"]["value"].get("artifact_digest") == digest and not x["stale"]
                        for x in r["records"]
                    ),
                    children,
                    label="clearance visible",
                )
            catalog = gate._await_condition(
                lambda: get(art + "/v1/memories"),
                lambda r, count={1: 0, 2: 1, 3: 1, 4: 2}[n]: len(r["memories"]) == count,
                children,
                label="expected catalog",
            )
            cap_path = root / f"capabilities-{n}.json"
            cap = json.loads(
                (ASSETS / "capability-catalog.json")
                .read_text()
                .replace("embodied.slots/v1", f"{carrier}.slots/v1")
            )
            cap["operations"][-1]["description"] += f" Assigned carrier for this shift: {carrier}."
            cap_path.write_text(json.dumps(cap))
            capabilities = CanonicalCapabilityCatalog.from_json(cap)
            controller = HttpMissionController(ctrl, timeout_seconds=10)
            load_controls = []
            if n == 2 and args.mode == "deterministic":
                count = len(executions)
                load_controls = compare_loads(root, reader, capabilities, controller, source_digest)
                assert len(executions) == count
            loaded = observe_load("loaded")
            planner = CarrierPlanner(carrier, cargo_loaded=loaded)
            ports = (
                gate._build_live_llm_ports(cap_path, args.live_config)
                if args.mode == "live"
                else (planner, planner, None, None)
            )
            engine = MissionRequestEngine(
                approval_policy=ApprovalPolicy(rules=()),
                store=MissionRequestStore(root / f"s{n}.sqlite"),
                interpreter=ports[0],
                planner=ports[1],
                controller=controller,
                capability_catalog=capabilities,
                reviewer=ports[2],
                repairer=ports[3],
                max_repair_attempts=2 if args.mode == "live" else 0,
                grounding_reader=reader,
            )
            start = time.monotonic_ns()
            offset = len(executions)
            trace.body_urls.clear()
            record = engine.create(INSTRUCTION)
            assert record.lifecycle is MissionRequestLifecycle.ACCEPTED, (
                record.lifecycle,
                record.issues,
            )
            expected = "Failed" if n == 1 else "Completed"
            mission = gate._await_condition(
                lambda mid=record.mission_id: get(ctrl + f"/v1/missions/{mid}"),
                lambda r: r.get("status") in {"Failed", "Completed"},
                children,
                label="terminal mission",
            )
            assert mission["status"] == expected, (mission, executions)
            (event,) = executions[offset:]
            assert (
                event["node"] == carrier
                and event["request"]["invocation"]["mission_id"] == record.mission_id
            )
            (attempt,) = get(ctrl + f"/v1/missions/{record.mission_id}/execution-attempts")[
                "attempts"
            ]
            assert (
                attempt["execution_id"] == event["request"]["attempt_id"]
                and attempt["node_id"] == carrier
            )
            assert attempt["task_id"] == event["request"]["invocation"]["task_id"]
            assert attempt["status"] == expected
            assert event["route"] == ("far_door" if n == 2 else "near_door")
            snap = record.grounding_context
            assert snap is not None
            brief = build_memory_briefing(snap)
            metrics = reader.last_metrics
            assert metrics.request_id == record.request_id
            delivered = mission["status"] == "Completed"
            if delivered:
                box = event["terminal"]["box_settled"]
                assert (
                    not box["weld_active"]
                    and box["distance_to_loading_m"] <= 0.35
                    and box["box_speed_mps"] <= 0.01
                )
            if n == 1:
                published = gate._await_condition(
                    lambda: get(art + "/v1/memories"),
                    lambda r: len(r["memories"]) == 1,
                    children,
                    label="automatic Node publication",
                )["memories"][0]
                source_digest = published["artifact"]["content_digest"]
                st = stores[carrier]
                (local,) = st.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"]
                path = st.export(SCOPED_FAILURE_PROVIDER_ID, local)["path"]
                raw = (st.root / "exports" / SCOPED_FAILURE_PROVIDER_ID / path).read_bytes()
                with opener.open(art + "/v1/artifacts/" + source_digest[7:]) as response:
                    assert response.read() == raw
                doc = json.loads(raw)
                assert (
                    published["selector"] == local["selector"]
                    and "sha256:" + hashlib.sha256(raw).hexdigest() == source_digest
                )
                assert (
                    doc["source_execution_id"]
                    == published["source_execution_id"]
                    == event["request"]["attempt_id"]
                )
                assert (
                    doc["source_mission_id"] == record.mission_id
                    and doc["scene_id"] == world["scene"]
                    and doc["world_digest"] == world["digest"]
                )
                (root / "published.json").write_bytes(raw)
            if n in {2, 3}:
                (memory,) = snap.memory_evidence
                assert (
                    memory.artifact
                    and memory.artifact["content_digest"] == source_digest
                    and metrics.body_requests >= 1
                )
                (summary,) = brief.failure_summaries.values()
                assert isinstance(summary, dict) and summary["superseded"] is (n == 3)
            if n == 4:
                reasons = [
                    g.detail.rsplit(": ", 1)[-1]
                    for g in snap.gaps
                    if g.code == "memory_candidate_excluded"
                ]
                assert (
                    sorted(reasons) == ["provider_not_admitted", "scene_mismatch"]
                    and not snap.memory_evidence
                )
                (foreign,) = [
                    m for m in catalog["memories"] if m["provider_id"] == SCOPED_FAILURE_PROVIDER_ID
                ]
                assert trace.body_urls == [
                    art + "/v1/artifacts/" + foreign["artifact"]["content_digest"][7:]
                ]
                assert not brief.failure_summaries and "forbidden-fixture-text" not in json.dumps(
                    brief.to_json()
                )
            elapsed = (event["execute_ns"] - start) / 1e6
            outcomes.append(
                dict(
                    scenario=n,
                    case_name={
                        1: "S1_carrier_a_auto_distill",
                        2: "S2_carrier_b_reroutes_far_door",
                        3: "S3_carrier_b_near_door_recovered",
                        4: "S4_carrier_b_isolates_foreign_and_unauthorized",
                    }[n],
                    cargo_loaded=loaded,
                    load_controls=load_controls,
                    first_execute_route=event["route"],
                    delivered=delivered,
                    mission_id=record.mission_id,
                    terminal_status=expected,
                    controller_attempt=attempt,
                    metrics=asdict(metrics),
                    pre_first_execute_ms=elapsed,
                    pre_first_execute_overhead_ms=metrics.memory_retrieval_latency_ms,
                    stale_misuse_count=int(n == 3 and event["route"] != "near_door"),
                    event=event,
                    briefing=brief.to_json(),
                    body_urls=trace.body_urls.copy(),
                    gaps=[g.to_json() for g in snap.gaps],
                )
            )
    return outcomes


def main() -> None:
    """Allocate fresh evidence directories and run all four immutable cohorts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["deterministic", "live"], default="deterministic")
    parser.add_argument("--live-config", type=Path)
    parser.add_argument("--output-dir", type=Path)
    for flag, exe in [("controller", "integration-server"), ("node", "roboguide-node")]:
        parser.add_argument(
            f"--{flag}-bin", type=Path, default=gate.REPO_ROOT / "target/debug" / exe
        )
    args = parser.parse_args()
    if args.mode == "live" and not args.live_config:
        parser.error("--live requires --live-config")
    root = (
        args.output_dir.absolute()
        if args.output_dir
        else Path(tempfile.mkdtemp(prefix="rg-crate-exp-gate-"))
    )
    gate._prepare_output_dir(root)
    print(root, flush=True)
    gate._ensure_loopback_no_proxy()
    args.controller_bin = args.controller_bin.resolve()
    args.node_bin = args.node_bin.resolve()
    results = cohort(root / "handoff", args, False) + cohort(root / "isolation", args, True)
    report = dict(
        mode=args.mode,
        cases=results,
        first_trip_delivery_rate=sum(r["delivered"] for r in results) / len(results),
        stale_misuse_count=sum(r["stale_misuse_count"] for r in results),
    )
    (root / "gate-result.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
