"""Serve the existing camera, state, and Pilot workflows from one local process."""

import argparse
import json
import signal
import threading
import time
from contextlib import ExitStack
from pathlib import Path

from artifact_client import upload_capture
from camera_adapter import Captures
from camera_adapter import handler_type as camera_handler
from robonix_task.adapter import Adapter, Server
from robonix_task.adapter import Handler as PilotHandler
from robonix_task.chassis_state import ChassisStateObserver
from robonix_task.delivery import DeliveryBinding, DeliverySettlement, DeliveryTerminalSource
from robonix_task.embodied_memory import SCOPED_FAILURE_PROVIDER_ID, EmbodiedMemoryStore
from robonix_task.host import inspect_host
from robonix_task.observation_workers import ObservationWorkers
from robonix_task.origin import OriginStore
from robonix_task.physical_observation import entity_reference, physical_observation
from robonix_task.position import annotate_mapping_age
from robonix_task.protocol import Liaison
from robonix_task.scene_targets import SceneTargetObserver
from status_bridge import Status
from status_bridge import handler_type as observer_handler


def combined_handler(
    captures,
    observer,
    origins=None,
    node_id=None,
    chassis=None,
    physical_entity=None,
    scene_targets=None,
    embodied=None,
    delivery_terminals=None,
):
    """Keep the existing route implementations and disambiguate readiness paths."""
    camera = camera_handler(captures)
    state = observer_handler(observer)

    def snapshot():
        """Attach the optional original chassis observation to the normal Node State snapshot."""
        value = observer.read()
        if chassis is not None:
            value["chassis"] = chassis.read()
        return value

    class Handler(PilotHandler, camera):
        """Share a bounded HTTP listener while each module retains its own data."""

        def do_GET(self):
            """Select the module by the fixed Node workflow route."""
            if self.path.startswith("/v1/world/scene-targets"):
                if self.path != "/v1/world/scene-targets":
                    self.reply(404, {"error": "unknown Scene World route"})
                elif scene_targets is None:
                    self.reply(404, {"error": "Scene target profile disabled"})
                else:
                    self.reply(200, scene_targets.read())
            elif self.path == "/v1/world/entity-reference":
                if physical_entity is None:
                    self.reply(404, {"error": "physical World profile disabled"})
                else:
                    self.reply(200, entity_reference(physical_entity))
            elif self.path == "/v1/world/physical-observation":
                if physical_entity is None:
                    self.reply(404, {"error": "physical World profile disabled"})
                else:
                    value = annotate_mapping_age(snapshot(), time.time_ns())
                    self.reply(200, physical_observation(value, physical_entity))
            elif self.path.startswith("/v1/world/passages/"):
                if embodied is None:
                    self.reply(404, {"error": "embodied memory profile disabled"})
                else:
                    pid = self.path.removeprefix("/v1/world/passages/")
                    doc = embodied.read_passage_state(pid)
                    if doc is None:
                        self.reply(404, {"error": "passage observation absent"})
                    else:
                        self.reply(200, doc)
            elif self.path.startswith("/v1/embodied/discover/"):
                if embodied is None:
                    self.reply(404, {"error": "embodied memory profile disabled"})
                else:
                    prov = self.path.removeprefix("/v1/embodied/discover/")
                    try:
                        if prov == SCOPED_FAILURE_PROVIDER_ID and delivery_terminals is not None:
                            if not delivery_terminals.ready():
                                self.reply(503, {"error": "delivery terminal source unavailable"})
                                return
                        self.reply(200, embodied.discover(prov))
                    except (ValueError, OSError, TypeError, KeyError, OverflowError):
                        self.reply(503, {"error": "embodied discovery unavailable"})
            elif self.path == "/v1/embodied/readiness":
                if embodied is None:
                    self.reply(404, {"error": "embodied memory profile disabled"})
                else:
                    self.reply(200, {"state": "READY", "detail": "embodied memory store open"})
            elif self.path.startswith("/v1/world/"):
                self.reply(404, {"error": "unknown World route"})
            elif self.path == "/v1/host/status":
                if node_id is None:
                    self.reply(404, {"error": "host inspection profile disabled"})
                else:
                    self.reply(200, inspect_host(node_id, snapshot()))
            elif self.path.startswith("/v1/origins/"):
                if origins is None:
                    self.reply(404, {"error": "origin profile disabled"})
                elif self.path == "/v1/origins/discover":
                    try:
                        self.reply(200, origins.discover())
                    except (ValueError, OSError):
                        self.reply(503, {"error": "origin content unavailable"})
                elif self.path == "/v1/origins/readiness":
                    self.reply(200, {"state": "READY", "detail": "immutable origin store open"})
                else:
                    self.reply(404, {"error": "route not found"})
            elif self.path == "/v1/pilot/executions/device-safe-state":
                adapter = getattr(self.server, "adapter", None)
                if chassis is None or adapter is None:
                    self.reply(
                        404,
                        {
                            "error": "device safe-state profile requires "
                            "--chassis-state and Pilot adapter"
                        },
                    )
                else:
                    self.reply(
                        200,
                        adapter.journal.device_safe_state_observations(chassis.read()),
                    )
            elif self.path.startswith("/v1/pilot/"):
                self.path = "/v1/" + self.path.removeprefix("/v1/pilot/")
                PilotHandler.do_GET(self)
            elif self.path == "/v1/state":
                value = annotate_mapping_age(snapshot(), time.time_ns())
                value["atlas"]["providers"] = [
                    {"id": p["id"], "state": p["state"]}
                    for p in value["atlas"].get("providers", [])
                ]
                raw = json.dumps(value, allow_nan=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif self.path in ("/v1/catalog", "/v1/observer/health"):
                if self.path == "/v1/observer/health":
                    self.path = "/v1/health"
                state.do_GET(self)
            else:
                camera.do_GET(self)

        def do_POST(self):
            """Send capture and execution requests to their original owners."""
            if self.path.startswith("/v1/embodied/"):
                if embodied is None:
                    self.reply(404, {"error": "embodied memory profile disabled"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if self.headers.get("Transfer-Encoding") or not 0 < length <= 65536:
                        raise ValueError("bounded Content-Length required")
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError("incomplete request")
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        raise ValueError("object required")
                    if self.path in ("/v1/embodied/status", "/v1/embodied/cancel"):
                        value = embodied.status(body["handle"])
                    elif self.path.startswith("/v1/embodied/export/"):
                        prov = self.path.removeprefix("/v1/embodied/export/")
                        value = embodied.export(prov, body["manifest"])
                    else:
                        self.reply(404, {"error": "route not found"})
                        return
                    self.reply(200, value)
                except (ValueError, KeyError, TypeError, OSError):
                    self.reply(409, {"error": "embodied request refused"})
            elif self.path.startswith("/v1/origins/"):
                if origins is None:
                    self.reply(404, {"error": "origin profile disabled"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if self.headers.get("Transfer-Encoding") or not 0 < length <= 65536:
                        raise ValueError("bounded Content-Length required")
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError("incomplete request")
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        raise ValueError("object required")
                    if self.path == "/v1/origins/capture":
                        value = origins.capture(body, observer.read())
                    elif self.path in ("/v1/origins/status", "/v1/origins/cancel"):
                        if set(body) != {"handle"}:
                            raise ValueError("exact handle required")
                        value = origins.status(body["handle"])
                    elif self.path == "/v1/origins/export":
                        if set(body) != {"manifest"}:
                            raise ValueError("exact manifest required")
                        value = origins.export(body["manifest"])
                    else:
                        self.reply(404, {"error": "route not found"})
                        return
                    self.reply(200, value)
                except (ValueError, KeyError, TypeError, OSError):
                    self.reply(409, {"error": "origin request refused or content unavailable"})
            elif self.path in (
                "/v1/captures",
                "/v1/captures/status",
                "/v1/captures/cancel",
            ):
                camera.do_POST(self)
            else:
                PilotHandler.do_POST(self)

    return Handler


def stop_captures(captures):
    """Join admitted capture work before releasing its existing journal."""
    captures.closed.set()
    for job in captures.jobs:
        job.join()
    captures.db.close()


def main():
    """Run one loopback service with an explicit optional task-delegation profile."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-root", type=Path, required=True)
    parser.add_argument("--pilot-journal", type=Path, required=True)
    parser.add_argument("--codegen", type=Path, required=True)
    parser.add_argument("--artifact-origin", required=True)
    parser.add_argument("--pki", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18112)
    parser.add_argument("--delegate-profile")
    parser.add_argument("--origin-root", type=Path)
    parser.add_argument("--origin-node-id")
    parser.add_argument("--node-id")
    parser.add_argument("--chassis-state", action="store_true")
    parser.add_argument("--physical-entity")
    parser.add_argument("--embodied-memory-root", type=Path)
    parser.add_argument("--delivery-terminals", type=Path)
    parser.add_argument("--delivery-scene")
    parser.add_argument("--delivery-world-digest")
    parser.add_argument("--delivery-robot-kind")
    parser.add_argument("--delivery-region")
    args = parser.parse_args()
    if args.physical_entity is not None:
        entity_reference(args.physical_entity)
    delivery_fields = (
        args.delivery_terminals,
        args.delivery_scene,
        args.delivery_world_digest,
        args.delivery_robot_kind,
        args.delivery_region,
    )
    if any(field is not None for field in delivery_fields) and not (
        all(delivery_fields) and args.node_id and args.embodied_memory_root
    ):
        parser.error(
            "delivery terminals need all delivery bindings, node-id and embodied-memory-root"
        )
    if (args.origin_root is None) != (args.origin_node_id is None):
        parser.error("origin-root and origin-node-id must be supplied together")

    def publish(path, execution_id):
        """Reuse the existing authenticated upload and finalization path."""
        return upload_capture(
            path,
            origin=args.artifact_origin,
            ca_cert=args.pki / "ca.crt",
            client_cert=args.pki / "node.crt",
            client_key=args.pki / "node.key",
            capture_id=execution_id,
            timeout=15.0,
        )

    stopping = threading.Event()

    def request_stop(_signum, _frame):
        """Let the serving thread exit its request loop without signal deadlock."""
        stopping.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    with ExitStack() as cleanup:
        pilot = Adapter(
            args.pilot_journal,
            Liaison("127.0.0.1:50051", "rg/local-task", "local:rg-local-task"),
            allowed_operations=("task.delegate@v1",),
            enabled=args.delegate_profile is not None,
            task_results=True,
            task_profile=args.delegate_profile,
        )
        cleanup.callback(pilot.close)
        # Reserve the previous camera listener before opening its writable store.
        server = Server(args.port, pilot)
        try:
            observer = Status(args.codegen)
            scene_targets = (
                SceneTargetObserver(args.physical_entity, args.node_id)
                if args.physical_entity is not None and args.node_id is not None
                else None
            )
            chassis = ChassisStateObserver() if args.chassis_state else None
            if chassis is not None:
                cleanup.callback(chassis.close)
            captures = Captures(args.capture_root, publisher=publish)
            cleanup.callback(stop_captures, captures)
            origins = (
                OriginStore(args.origin_root, args.origin_node_id)
                if args.origin_root is not None
                else None
            )
            if origins is not None:
                cleanup.callback(origins.close)
            embodied = (
                EmbodiedMemoryStore(
                    args.embodied_memory_root,
                    args.node_id or "embodied-node",
                    entity_id=args.physical_entity,
                )
                if args.embodied_memory_root is not None
                else None
            )
            if embodied is not None:
                cleanup.callback(embodied.close)
            terminals = None
            if args.delivery_terminals is not None:
                binding = DeliveryBinding(
                    args.delivery_scene,
                    args.delivery_world_digest,
                    args.delivery_robot_kind,
                    args.delivery_region,
                )
                terminals = DeliveryTerminalSource(
                    args.delivery_terminals, DeliverySettlement(embodied, binding)
                )
                terminals.start()
                cleanup.callback(terminals.close)
            server.RequestHandlerClass = combined_handler(
                captures,
                observer,
                origins,
                args.node_id,
                chassis,
                args.physical_entity,
                scene_targets,
                embodied,
                terminals,
            )
            server.timeout = 0.5

            def sample_sensors():
                """Sample sensors and optional Scene data without blocking chassis reads."""
                observer.sample()
                if scene_targets is not None:
                    scene_targets.sample()

            workers = ObservationWorkers(
                sample_sensors, chassis.sample if chassis is not None else None, stopping
            )
            cleanup.callback(workers.close)
            workers.start()
            while not stopping.is_set():
                server.handle_request()
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
