"""Run the delivery memory contract through the HTTP service across fresh processes."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import check_crate_experience_loop as delivery
import check_embodied_memory_loop as gate
import check_hospital_supply_loop as supply
from mission.api import MissionRequestHttpServer
from mission.approval import ApprovalPolicy
from mission.capability_catalog import CanonicalCapabilityCatalog
from mission.controller import HttpMissionController
from mission.embodied_evidence import FAILURE_EPISODE_V2_SCHEMA, PASSAGE_STATE_SCHEMA
from mission.failure_refresh import FailureRefreshPolicy
from mission.grounding_reader import HttpMissionGroundingReader
from mission.request_engine import MissionRequestEngine
from mission.request_store import MissionRequestStore
from robonix_task.embodied_memory import SCOPED_FAILURE_PROVIDER_ID


def serve(
    db: Path, carrier: str, ctrl: str, art: str, world: str, provider: str, port: int, stop: Any
) -> None:
    """Own one service lease with the production HTTP and refresh workers in this process."""
    reader = HttpMissionGroundingReader(
        ctrl,
        art,
        5,
        32,
        32,
        admitted_world_payload_schemas=frozenset({PASSAGE_STATE_SCHEMA}),
        admitted_memory_content_schemas=frozenset({FAILURE_EPISODE_V2_SCHEMA}),
        admitted_memory_providers=frozenset({provider}),
        expected_world_digest=world,
        scene_topology_path=supply.ASSETS / "scene-topology.json",
        passage_scope=supply.SCOPE,
    )
    catalog = CanonicalCapabilityCatalog.from_json(
        json.loads(
            (supply.ASSETS / "capability-catalog.json")
            .read_text()
            .replace("embodied.slots/v1", f"{carrier}.slots/v1")
        )
    )
    planner = supply.SupplyPlanner(carrier)
    engine = MissionRequestEngine(
        store=MissionRequestStore(db),
        interpreter=planner,
        planner=planner,
        controller=HttpMissionController(ctrl, timeout_seconds=10),
        capability_catalog=catalog,
        approval_policy=ApprovalPolicy(rules=()),
        grounding_reader=reader,
        passage_scope=supply.SCOPE,
        failure_refresh=FailureRefreshPolicy("local", 1, 32),
    )
    with MissionRequestHttpServer(("127.0.0.1", port), engine, 65536) as server:
        server.timeout = 0.2
        while not stop.is_set():
            server.handle_request()


class Client:
    """Use ordinary loopback requests with explicit intent and stable idempotency keys."""

    def __init__(self, port: int) -> None:
        """Bind only the gate-owned service address."""
        self.host = f"http://127.0.0.1:{port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(
        self, path: str, body: dict[str, Any] | None = None, key: str = ""
    ) -> dict[str, Any]:
        """Decode service results, returning 503 only for the startup readiness probe."""
        message = urllib.request.Request(
            self.host + path,
            data=json.dumps(body).encode() if body else None,
            headers={"Content-Type": "application/json", "Idempotency-Key": key} if key else {},
        )
        try:
            with self.opener.open(message, timeout=40) as response:
                result: dict[str, Any] = json.load(response)
                return result
        except urllib.error.HTTPError as error:
            if path != "/readyz" or error.code != 503:
                raise RuntimeError(
                    f"{path} returned {error.code}: {error.read()[:256]!r}"
                ) from error
            return dict(json.load(error))

    def draft(self, key: str) -> dict[str, Any]:
        """Deliberate without a grant so that late changes can be tested independently."""
        return self.request(
            "/v1/mission-requests",
            dict(
                schema_version="roboguide.mission-request-create/v0.2",
                instruction=supply.INSTRUCTION,
                submission_mode="draft_only",
            ),
            key,
        )

    def execute(self, draft: dict[str, Any], key: str) -> dict[str, Any]:
        """Grant only this draft revision and its exact digest."""
        return self.request(
            f"/v1/mission-requests/{draft['request_id']}/execute",
            dict(draft_revision=draft["draft_revision"], draft_digest=draft["draft_digest"]),
            key,
        )

    def metrics(self) -> dict[str, Any]:
        """Read aggregate verification counters through the ordinary metrics route."""
        return dict(self.request("/metrics")["failure_index"])


@contextmanager
def service(
    root: Path,
    run: delivery.DeliveryCluster,
    carrier: str,
    provider: str = SCOPED_FAILURE_PROVIDER_ID,
) -> Iterator[Client]:
    """Restart using the same request store, with a new process and an empty local index."""
    ctx = multiprocessing.get_context("spawn")
    stop = ctx.Event()
    port = gate._free_port()
    process = ctx.Process(
        target=serve,
        args=(
            root / f"{carrier}.sqlite",
            carrier,
            run.ctrl,
            run.art,
            run.world["digest"],
            provider,
            port,
            stop,
        ),
    )
    process.start()
    try:
        client = Client(port)
        gate._await_condition(
            lambda: client.request("/readyz"),
            lambda r: r.get("ready") is True and r.get("failure_index") == "ready",
            run.children,
            label=f"{carrier} index warmup",
            timeout=180,
        )
        assert process.is_alive()
        yield client
    finally:
        stop.set()
        process.join(15)
        if process.is_alive():
            process.terminate()
            process.join(5)
        if process.exitcode != 0:
            raise RuntimeError(f"service exit code {process.exitcode}")


def dispatch(
    client: Client,
    run: delivery.DeliveryCluster,
    draft: dict[str, Any],
    key: str,
    carrier: str,
    passage: str,
    expected: str,
) -> dict[str, Any]:
    """Check one physical result, then replay only the idempotent HTTP command."""
    assert draft["lifecycle"] == "AwaitingExecution"
    before = len(run.executions)
    record = client.execute(draft, key)
    assert record["lifecycle"] == "Accepted", record.get("issues")
    assert client.execute(draft, key) == record
    url = run.ctrl + "/v1/missions/" + record["mission_id"]
    gate._await_condition(
        lambda: run.get(url), lambda r: r["status"] == expected, run.children, label=key
    )
    (event,) = run.executions[before:]
    (attempt,) = run.get(url + "/execution-attempts")["attempts"]
    assert event["request"]["attempt_id"] == attempt["execution_id"]
    assert attempt["node_id"] == carrier == event["node"] and attempt["status"] == expected
    assert event["route"] == passage
    if expected == "Completed":
        box = event["terminal"]["box_settled"]
        assert (
            not box["weld_active"]
            and box["distance_to_loading_m"] <= 0.35
            and box["box_speed_mps"] <= 0.01
        )
    else:
        refusal = event["terminal"]["refusal_receipt"]
        assert refusal["door_id"] == passage and refusal["stop_span_seconds"] >= 4
        assert refusal["stop_displacement_m"] <= 0.01 and refusal["robot_speed_mps"] <= 0.01
    print(key, passage, expected, flush=True)
    return dict(
        route=passage, attempt=attempt, request_id=record["request_id"], terminal=event["terminal"]
    )


def exercise(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Verify first-task memory use, incremental refresh, cold rejoin and revoked admission."""
    with delivery.delivery_cluster(
        root / "runtime",
        args,
        assets=supply.ASSETS,
        model="hospital.xml",
        scene="hospital-north",
        origin="stores",
        passage="staff_gate",
    ) as run:
        run.world["restriction"] = "staff"
        with service(root, run, "carrier-a") as a:
            first = dispatch(
                a, run, a.draft("first"), "execute-first", "carrier-a", "staff_gate", "Failed"
            )
        (source,) = supply.wait_catalog(run, 1)
        digest = source["artifact"]["content_digest"]
        assert source["source_execution_id"] == first["attempt"]["execution_id"]
        supply.seed_noise(run, 99, "hospital-south")
        supply.wait_catalog(run, 100)
        print("100 catalog items committed", flush=True)
        start = time.monotonic()
        with service(root, run, "carrier-b") as b:
            startup_ms = (time.monotonic() - start) * 1000
            initial = b.metrics()
            assert initial["pending"] == 0 and initial["body_requests"] >= 100
            draft = b.draft("detour")
            evidence = draft["grounding_context"]["memory_evidence"]
            assert len(evidence) == 1 and evidence[0]["artifact"]["content_digest"] == digest
            detour = dispatch(
                b, run, draft, "execute-detour", "carrier-b", "supply_gate", "Completed"
            )
            before = b.metrics()
            supply.seed_noise(run, 2, "hospital-annex")
            supply.wait_catalog(run, 102)
            after = gate._await_condition(
                b.metrics,
                lambda m: m["pending"] == 0 and m["body_requests"] >= before["body_requests"] + 2,
                run.children,
                label="incremental refresh",
            )
            assert after["body_requests"] - before["body_requests"] == 2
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
                label="explicit clearance",
            )
            recovery = b.draft("recovery")
            assert recovery["lifecycle"] == "AwaitingExecution"
        start = time.monotonic()
        with service(root, run, "carrier-b") as restarted:
            restart_ms = (time.monotonic() - start) * 1000
            restart = restarted.metrics()
            assert restart["body_requests"] >= 102 and restart["pending"] == 0
            assert restarted.draft("recovery") == recovery
            cleared = dispatch(
                restarted,
                run,
                recovery,
                "execute-recovered",
                "carrier-b",
                "staff_gate",
                "Completed",
            )
            held = restarted.draft("hold-for-revocation")
            assert held["lifecycle"] == "AwaitingExecution"
        with service(root, run, "carrier-b", "other-provider") as revoked:
            refused = revoked.execute(held, "execute-revoked")
            assert refused["lifecycle"] == "Blocked" and refused["issues"] == [
                "passage_evidence_changed"
            ]
            assert revoked.metrics()["body_requests"] == 0
            assert len(run.executions) == 3
        return dict(
            first=first,
            detour=detour,
            cleared=cleared,
            startup_ms=startup_ms,
            restart_ms=restart_ms,
            startup=initial,
            restarted=restart,
            incremental_body_requests=2,
            revoked_status=refused["lifecycle"],
            revoked_reason=refused["issues"],
            dispatches=len(run.executions),
        )


def main() -> None:
    """Reserve a new output directory before opening any listener or worker."""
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
        else Path(tempfile.mkdtemp(prefix="rg-service-memory-"))
    )
    gate._prepare_output_dir(root)
    gate._ensure_loopback_no_proxy()
    print(root, flush=True)
    result = exercise(root, args)
    (root / "gate-result.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
