"""End-to-end checks of terminal-only distillation without changing Pilot authority."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from robonix_task.adapter import Adapter
from robonix_task.delivery import (
    TERMINAL_SCHEMA,
    DeliveryBinding,
    DeliverySettlement,
    DeliveryTerminalSource,
    NativeFailureReporter,
)
from robonix_task.embodied_memory import SCOPED_FAILURE_PROVIDER_ID, EmbodiedMemoryStore
from robonix_task.journal import Conflict, canonical
from robonix_task.protocol import Liaison, event_dict, message
from test_connector_world_routes import load_connector, read_json, serve
from test_protocol import wait_for
from test_task_results import TaskFixture

BINDING = DeliveryBinding("hospital", "sha256:" + "a" * 64, "wheeled", "stores")


def order():
    """Bind the original command to one named route and operation."""
    return dict(
        attempt_id="attempt-1",
        budget_ms=5000,
        invocation=dict(
            mission_id="m1",
            task_id="task-1",
            execution_id="attempt-1",
            intent=dict(
                operation="object.relocate@v1",
                objective="Local delivery fixture",
                parameters={"route_id": "staff_gate"},
            ),
        ),
    )


def refusal():
    """Provide a structured stop observation with no free-form instruction."""
    return dict(
        attempt_id="attempt-1",
        door_id="staff_gate",
        refusal="ACCESS_REFUSED",
        cargo_loaded=True,
        stop_span_seconds=4,
        robot_speed_mps=0,
        stop_displacement_m=0.001,
        unix_ns=1234567000,
    )


class LeafFixture(TaskFixture):
    """Return one structured tool receipt in the ordinary native protobuf stream."""

    variation = "valid"

    def submit(self, req, context):
        """Attach a failed tool observation to the final owned plan before TaskState."""
        for raw in super().submit(req, context):
            event = event_dict(raw)
            state = event.get("node_state", {})
            if not (state.get("plan_id") == "plan-2" and state.get("state") == 2):
                yield raw
                continue
            receipt = refusal()
            if self.variation == "other_attempt":
                receipt["attempt_id"] = "different"
            if self.variation == "bad_stop":
                receipt["stop_span_seconds"] = 1
            doc = dict(
                schema="roboguide.local.delivery-refusal/v0.1",
                session_id="other" if self.variation == "different_session" else req.session_id,
                plan_id="plan-2",
                call_id="call-1",
                refusal_receipt=receipt,
            )
            leaf = dict(
                provider_id="other" if self.variation == "other_provider" else "doors",
                contract_id="local.access@v1",
                call_id="call-1",
                success=False,
                output="Failure narrative only" if self.variation == "text" else canonical(doc),
            )
            yield self.encode(
                message(
                    "robonix.pilot.PilotEvent",
                    event_kind=5,
                    session_id=req.session_id,
                    node_state=dict(plan_id="plan-2", node_index=0, state=3, leaf_result=leaf),
                )
            )


class DeliveryTests(unittest.TestCase):
    """Protect native outcomes, receipt binding, local recovery and provider publication."""

    def test_native_failure_and_restart(self):
        """Run real loopback gRPC, restart and reject text, foreign and unconfirmed observations."""
        for variation in (
            "valid",
            "text",
            "other_attempt",
            "bad_stop",
            "different_session",
            "other_provider",
            "successful",
            "restart",
        ):
            with self.subTest(variation=variation), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fixture = LeafFixture(
                    root, mode="done" if variation == "successful" else "failed-task"
                )
                fixture.variation = variation
                with (
                    closing(fixture),
                    closing(EmbodiedMemoryStore(root / "store", "carrier")) as store,
                ):
                    settle = DeliverySettlement(store, BINDING)
                    reporter = NativeFailureReporter(settle, "doors", "local.access@v1")

                    def adapter(root=root, fixture=fixture, reporter=reporter):
                        """Reuse the same durable deployment identity with a fresh client."""
                        return Adapter(
                            root / "journal",
                            Liaison(fixture.endpoint, "rg/test", "local:test"),
                            allowed_operations=("object.relocate@v1",),
                            enabled=True,
                            task_results=True,
                            failure_reporter=reporter,
                        )

                    with closing(adapter()) as app:

                        def perform():
                            """Wait for the native terminal and all post-commit work."""
                            row = app.submit(order())
                            wait_for(lambda: not app.jobs)
                            return app.status(row["handle"])

                        if variation == "restart":
                            with patch.object(
                                settle, "settle", side_effect=OSError("storage offline")
                            ):
                                row = perform()
                        else:
                            row = perform()
                        self.assertEqual(
                            row["state"], "SUCCEEDED" if variation == "successful" else "FAILED"
                        )
                    before = store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"]
                    self.assertEqual(len(before), int(variation == "valid"))
                    with closing(adapter()) as restored:
                        self.assertEqual(restored.submit(order())["state"], row["state"])
                        self.assertEqual(len(fixture.tasks), 1)
                        self.assertEqual(len(fixture.aborts), 0)
                    after = store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"]
                    self.assertEqual(len(after), int(variation in {"valid", "restart"}))
                    if after:
                        self.assertEqual(after[0]["source_execution_id"], row["attempt"])
                        self.assertEqual(
                            after[0]["source_task_ref"], dict(mission_id="m1", task_id="task-1")
                        )

    def test_connector_ingests_only_original_committed_bytes(self):
        """Poll the actual Connector, bind the source to one deployment and verify replay."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox = root / "source"
            inbox.mkdir()
            connector = load_connector()
            with closing(EmbodiedMemoryStore(root / "store", "cart")) as store:
                binding = BINDING.identity(store)
                source = DeliveryTerminalSource(inbox, DeliverySettlement(store, BINDING))
                source.start()
                self.addCleanup(source.close)
                wait_for(source.ready)
                url = "/v1/embodied/discover/" + SCOPED_FAILURE_PROVIDER_ID
                with serve(
                    connector.combined_handler(
                        None, None, embodied=store, delivery_terminals=source
                    )
                ) as server:
                    self.assertEqual(read_json(server, url)["manifests"], [])
                    payload = dict(
                        schema=TERMINAL_SCHEMA,
                        binding=binding,
                        request=order(),
                        terminal=dict(state="FAILED", handle="local", refusal_receipt=refusal()),
                    )
                    raw = canonical(payload).encode()
                    path = inbox / (hashlib.sha256(raw).hexdigest() + ".json")
                    path.write_bytes(raw)
                    wait_for(lambda: store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"])
                    original = read_json(server, url)["manifests"]
                    self.assertEqual(len(original), 1)
                    self.assertEqual(original, read_json(server, url)["manifests"])
                    bad = inbox / ("0" * 64 + ".json")
                    bad.write_bytes(raw)
                    wait_for(lambda: not source.ready())
                    with self.assertRaises(HTTPError) as error:
                        read_json(server, url)
                    self.assertEqual(error.exception.code, 503)
                    bad.unlink()
                    wait_for(source.ready)
                    payload["binding"]["scene_id"] = "another"
                    raw = canonical(payload).encode()
                    foreign = inbox / (hashlib.sha256(raw).hexdigest() + ".json")
                    foreign.write_bytes(raw)
                    wait_for(lambda: not source.ready())
                    with self.assertRaises(HTTPError):
                        read_json(server, url)
                    foreign.unlink()
                    wait_for(source.ready)
                    self.assertEqual(original, read_json(server, url)["manifests"])
                source.close()
                replay = DeliveryTerminalSource(inbox, DeliverySettlement(store, BINDING))
                replay.ingest()
                self.assertEqual(len(store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"]), 1)

    def test_wrapper_preserves_original_failure_and_rejects_conflicting_source(self):
        """A failing store cannot turn a failed delivery into Unknown or success."""
        with (
            tempfile.TemporaryDirectory() as tmp,
            closing(EmbodiedMemoryStore(Path(tmp), "cart")) as store,
        ):
            settle = DeliverySettlement(store, BINDING)
            terminal = dict(
                state="FAILED", handle="local", refusal_receipt=refusal(), detail="original"
            )
            with patch.object(store, "settle_delivery_workflow", side_effect=OSError("offline")):
                response = settle.wrap(lambda _: terminal)(order())
            self.assertEqual(response, {**terminal, "memory_status": "rejected"})
            wrong = order()
            wrong["invocation"]["intent"]["parameters"]["route_id"] = "supply_gate"
            with self.assertRaises(Conflict):
                settle.settle(wrong, terminal)
            for state in ("UNKNOWN", "CANCELED", "SUCCEEDED"):
                unchanged = {**terminal, "state": state}
                self.assertIs(settle.settle(order(), unchanged), unchanged)
            self.assertEqual(store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"], [])
