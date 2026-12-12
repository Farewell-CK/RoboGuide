"""Unit tests for EmbodiedMemoryStore persistence, monotonic age, and export checks."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from robonix_task.embodied_memory import (
    FAILURE_PROVIDER_ID,
    PASSAGE_PROVIDER_ID,
    SIGHTING_PROVIDER_ID,
    EmbodiedMemoryStore,
)
from robonix_task.journal import Conflict


class EmbodiedMemoryStoreTests(unittest.TestCase):
    """Verify single-writer lock, advancing sample_age_ms, and restart verification."""

    def test_passage_sample_age_advances_monotonically_without_faking_freshness(self) -> None:
        """Repeated reads of an unchanged passage observation advance sample_age_ms."""
        with tempfile.TemporaryDirectory() as tmp:
            store = EmbodiedMemoryStore(Path(tmp) / "store", "dog-a", entity_id="dog-a")
            try:
                receipt = store.record_passage_observation(
                    passage_id="east_door",
                    status="closed",
                    max_age_ms=5000,
                    initial_sample_age_ms=120,
                    mission_id="mission-1",
                    task_id="task-1",
                    attempt_id="attempt-1",
                )
                self.assertEqual(receipt["state"], "SUCCEEDED")
                first = store.read_passage_state("east_door")
                assert first is not None
                self.assertGreaterEqual(first["sample_age_ms"], 120)
                time.sleep(0.03)
                second = store.read_passage_state("east_door")
                assert second is not None
                self.assertGreater(second["sample_age_ms"], first["sample_age_ms"])
                self.assertFalse(second["motion_authorized"])
                self.assertFalse(second["localization_verified"])
            finally:
                store.close()

    def test_exclusive_lock_discover_export_and_restart_recovery(self) -> None:
        """Store refuses concurrent writers, exports verified bytes, and reloads cleanly."""
        with tempfile.TemporaryDirectory() as tmp:
            root_dir = Path(tmp) / "store"
            store = EmbodiedMemoryStore(root_dir, "dog-a", entity_id="dog-a")
            try:
                with self.assertRaises(Conflict):
                    EmbodiedMemoryStore(root_dir, "dog-a", entity_id="dog-a")
                store.record_passage_observation(
                    passage_id="east_door",
                    status="closed",
                    mission_id="m1",
                    task_id="t1",
                    attempt_id="att-p1",
                )
                store.record_object_sighting(
                    object_id="red_toolbox",
                    object_category="tool_container",
                    region_id="lab_b",
                    mission_id="m2",
                    task_id="t2",
                    attempt_id="att-s1",
                )
                store.record_failure_episode(
                    region_id="north_ramp",
                    passage_id="north_ramp_passage",
                    operation_contract="mobility.navigate@v1",
                    robot_kind="wheeled",
                    failure_category="terrain_slip",
                    summary="wheel slip on wet incline",
                    mission_id="m3",
                    task_id="t3",
                    attempt_id="att-f1",
                )
                p_disc = store.discover(PASSAGE_PROVIDER_ID)
                s_disc = store.discover(SIGHTING_PROVIDER_ID)
                f_disc = store.discover(FAILURE_PROVIDER_ID)
                self.assertEqual(len(p_disc["manifests"]), 1)
                self.assertEqual(len(s_disc["manifests"]), 1)
                self.assertEqual(len(f_disc["manifests"]), 1)
                exp = store.export(SIGHTING_PROVIDER_ID, s_disc["manifests"][0])
                self.assertEqual(exp["path"], "sighting-red_toolbox-dog-a--r1.json")
            finally:
                store.close()

            reopened = EmbodiedMemoryStore(root_dir, "dog-a", entity_id="dog-a")
            try:
                self.assertEqual(len(reopened.discover(FAILURE_PROVIDER_ID)["manifests"]), 1)
            finally:
                reopened.close()

    def test_inspect_missing_observation_fails_closed_without_writing_state_or_memory(self) -> None:
        """Missing or invalid passage observations must fail without fabricating open state."""
        with tempfile.TemporaryDirectory() as tmp:
            store = EmbodiedMemoryStore(Path(tmp) / "store", "dog-a", entity_id="dog-a")
            try:
                req = {
                    "attempt_id": "att-missing-1",
                    "invocation": {
                        "mission_id": "m-miss",
                        "task_id": "t-miss",
                        "intent": {"parameters": {"passage_id": "east_door"}},
                    },
                }
                with self.assertRaisesRegex(ValueError, "passage observation unavailable"):
                    store.inspect_passage_workflow(req, {})
                self.assertIsNone(store.read_passage_state("east_door"))
                self.assertEqual(store.discover(PASSAGE_PROVIDER_ID)["manifests"], [])

                with self.assertRaisesRegex(ValueError, "invalid passage observation status"):
                    store.inspect_passage_workflow(req, {"east_door": "unknown"})
                self.assertIsNone(store.read_passage_state("east_door"))
                self.assertEqual(store.discover(PASSAGE_PROVIDER_ID)["manifests"], [])
            finally:
                store.close()

    def test_idempotent_retry_preserves_original_live_state_and_clock(self) -> None:
        """Retrying with the same attempt_id must not mutate live status or reset age clock."""
        with tempfile.TemporaryDirectory() as tmp:
            store = EmbodiedMemoryStore(Path(tmp) / "store", "dog-a", entity_id="dog-a")
            try:
                req = {
                    "attempt_id": "mission-1:task-1:attempt-1",
                    "invocation": {
                        "mission_id": "mission-1",
                        "task_id": "task-1",
                        "intent": {"parameters": {"passage_id": "east_door"}},
                    },
                }
                first_receipt = store.inspect_passage_workflow(req, {"east_door": "open"})
                self.assertEqual(first_receipt["state"], "SUCCEEDED")
                time.sleep(0.03)
                before_retry = store.read_passage_state("east_door")
                assert before_retry is not None
                self.assertEqual(before_retry["status"], "open")

                replay = store.inspect_passage_workflow(req, {"east_door": "closed"})
                self.assertEqual(replay["state"], "SUCCEEDED")
                self.assertEqual(replay["detail"], "idempotent replay")
                after_workflow_retry = store.read_passage_state("east_door")
                assert after_workflow_retry is not None
                self.assertEqual(after_workflow_retry["status"], "open")
                self.assertGreaterEqual(
                    after_workflow_retry["sample_age_ms"], before_retry["sample_age_ms"]
                )

                direct_replay = store.record_passage_observation(
                    passage_id="east_door",
                    status="closed",
                    mission_id="mission-1",
                    task_id="task-1",
                    attempt_id="mission-1:task-1:attempt-1",
                    publish_memory=True,
                )
                self.assertEqual(direct_replay["detail"], "idempotent replay")
                after_direct_retry = store.read_passage_state("east_door")
                assert after_direct_retry is not None
                self.assertEqual(after_direct_retry["status"], "open")
                self.assertGreaterEqual(
                    after_direct_retry["sample_age_ms"], after_workflow_retry["sample_age_ms"]
                )

                manifests = store.discover(PASSAGE_PROVIDER_ID)["manifests"]
                self.assertEqual(len(manifests), 1)
                exported = store.export(PASSAGE_PROVIDER_ID, manifests[0])
                exported_bytes = (
                    store.root / "exports" / PASSAGE_PROVIDER_ID / exported["path"]
                ).read_bytes()
                self.assertIn(b'"status":"open"', exported_bytes)

                other_passage_req = {
                    "attempt_id": "mission-1:task-1:attempt-1",
                    "invocation": {
                        "mission_id": "mission-1",
                        "task_id": "task-1",
                        "intent": {"parameters": {"passage_id": "west_door"}},
                    },
                }
                with self.assertRaises(Conflict):
                    store.inspect_passage_workflow(other_passage_req, {"west_door": "closed"})
            finally:
                store.close()

    def test_attempt_id_cannot_rebind_sighting_to_another_object(self) -> None:
        """Same attempt_id with a different object must conflict instead of silent replay."""
        with tempfile.TemporaryDirectory() as tmp:
            store = EmbodiedMemoryStore(Path(tmp) / "store", "dog-a", entity_id="dog-a")
            try:
                kwargs = {
                    "object_category": "tool_container",
                    "region_id": "lab_b",
                    "mission_id": "m1",
                    "task_id": "t1",
                    "attempt_id": "m1:t1:a1",
                }
                store.record_object_sighting(object_id="red_toolbox", **kwargs)
                replay = store.record_object_sighting(object_id="red_toolbox", **kwargs)
                self.assertEqual(replay["detail"], "idempotent replay")
                with self.assertRaises(Conflict):
                    store.record_object_sighting(object_id="blue_crate", **kwargs)
                self.assertEqual(len(store.discover(SIGHTING_PROVIDER_ID)["manifests"]), 1)
            finally:
                store.close()

    def test_interrupted_receipt_preserves_orphan_and_retries_exportably(self) -> None:
        """An uncommitted export survives a failed receipt without binding a later observation."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = EmbodiedMemoryStore(root, "dog-a")
            publish = store._publish

            def fail_receipt(path: Path, raw: bytes) -> None:
                """Interrupt only the durable receipt after the export bytes were linked."""
                if path.name.startswith("record-"):
                    raise OSError("receipt write interrupted")
                publish(path, raw)

            try:
                with patch.object(store, "_publish", side_effect=fail_receipt):
                    with self.assertRaisesRegex(OSError, "interrupted"):
                        store.record_passage_observation(
                            passage_id="door", status="open", attempt_id="a"
                        )
                self.assertIsNone(store.read_passage_state("door"))
            finally:
                store.close()
            directory = root / "exports" / PASSAGE_PROVIDER_ID
            (orphan,) = directory.iterdir()
            original = orphan.read_bytes()
            store = EmbodiedMemoryStore(root, "dog-a")
            try:
                self.assertEqual(store.discover(PASSAGE_PROVIDER_ID)["manifests"], [])
                result = store.record_passage_observation(
                    passage_id="door", status="closed", attempt_id="a"
                )
                self.assertEqual(result["state"], "SUCCEEDED")
                (manifest,) = store.discover(PASSAGE_PROVIDER_ID)["manifests"]
                exported = store.export(PASSAGE_PROVIDER_ID, manifest)
                self.assertEqual(
                    json.loads((directory / exported["path"]).read_bytes())["status"], "closed"
                )
                self.assertEqual(orphan.read_bytes(), original)
            finally:
                store.close()


class ConditionalFailureTests(unittest.TestCase):
    """Exercise terminal-only distillation and stable bindings over restart."""

    def test_capacity_preserves_failed_terminal_and_original_binding(self) -> None:
        """A full store cannot erase the executor terminal or accept a conflicting replay."""
        from robonix_task.embodied_memory import SCOPED_FAILURE_PROVIDER_ID

        with tempfile.TemporaryDirectory() as tmp:
            store = EmbodiedMemoryStore(Path(tmp), "a", max_records=1)
            try:

                def settle(attempt: str, task: str) -> dict:
                    """Send a real structured refusal through the normal settlement entry."""
                    request = dict(
                        attempt_id=attempt,
                        invocation=dict(
                            mission_id="m",
                            task_id=task,
                            operation="object.relocate@v1",
                            parameters={"route_id": "near_door"},
                        ),
                    )
                    terminal = dict(
                        state="FAILED",
                        handle=attempt,
                        detail="loaded refusal",
                        refusal_receipt=dict(
                            attempt_id=attempt,
                            door_id="near_door",
                            refusal="LOADED_CRATE_REFUSED",
                            crate_welded=True,
                            stop_span_seconds=4,
                            stop_displacement_m=0,
                            robot_speed_mps=0,
                            unix_ns=123000000,
                        ),
                    )
                    return store.settle_delivery_workflow(
                        request,
                        terminal,
                        scene_id="warehouse",
                        world_digest="sha256:" + "0" * 64,
                        robot_kind="wheeled",
                        region_id="pickup",
                    )

                first = settle("first", "t1")
                second = settle("second", "t2")
                self.assertEqual(second["state"], "FAILED")
                self.assertEqual(second["handle"], "second")
                self.assertEqual(second["detail"], "loaded refusal")
                self.assertEqual(second["memory_status"], "capacity_exhausted")
                self.assertEqual(second["refusal_receipt"]["attempt_id"], "second")
                self.assertEqual(settle("first", "t1")["refusal_receipt"], first["refusal_receipt"])
                with self.assertRaises(Conflict):
                    settle("first", "t2")
                self.assertEqual(len(store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"]), 1)
                self.assertFalse((store.root / "record-second.json").exists())
            finally:
                store.close()

    def test_distillation_and_cold_replay(self) -> None:
        """Only a matched measured terminal refusal creates one durable failure episode."""
        from robonix_task.embodied_memory import SCOPED_FAILURE_PROVIDER_ID

        request = {
            "attempt_id": "attempt-1",
            "invocation": {
                "mission_id": "mission",
                "task_id": "task",
                "operation": "object.relocate@v1",
                "parameters": {"route_id": "near_door"},
            },
        }
        receipt = dict(
            attempt_id="attempt-1",
            door_id="near_door",
            refusal="LOADED_CRATE_REFUSED",
            crate_welded=True,
            stop_span_seconds=4,
            robot_speed_mps=0.001,
            stop_displacement_m=0.001,
            unix_ns=555000000,
        )
        profile = dict(
            scene_id="warehouse",
            world_digest="sha256:" + "0" * 64,
            robot_kind="wheeled",
            region_id="pickup",
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = EmbodiedMemoryStore(Path(tmp), "a")
            try:
                for field, invalid in [
                    ("crate_welded", False),
                    ("robot_speed_mps", float("nan")),
                    ("stop_span_seconds", 1),
                    ("refusal", "UNCLASSIFIED_REFUSAL"),
                ]:
                    with self.assertRaises(ValueError):
                        store.distill_attempt_failure(
                            request, {**receipt, field: invalid}, **profile
                        )
                    terminal = {
                        "handle": request["attempt_id"],
                        "state": "FAILED",
                        "detail": "local delivery refused",
                        "refusal_receipt": {**receipt, field: invalid},
                    }
                    self.assertIs(
                        store.settle_delivery_workflow(request, terminal, **profile), terminal
                    )
                missing_door = receipt.copy()
                del missing_door["door_id"]
                for unbound in (missing_door, {**receipt, "door_id": "not a valid door"}):
                    with self.subTest(refusal_receipt=unbound):
                        terminal = {
                            "handle": request["attempt_id"],
                            "state": "FAILED",
                            "detail": "local delivery refused",
                            "refusal_receipt": unbound,
                        }
                        self.assertIs(
                            store.settle_delivery_workflow(request, terminal, **profile), terminal
                        )
                        self.assertEqual(
                            store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"], []
                        )
                for conflicting in (
                    {**missing_door, "attempt_id": "other"},
                    {**receipt, "door_id": "far_door"},
                ):
                    with self.subTest(refusal_receipt=conflicting), self.assertRaises(Conflict):
                        store.settle_delivery_workflow(
                            request, {"state": "FAILED", "refusal_receipt": conflicting}, **profile
                        )
                self.assertEqual(store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"], [])
                result = store.settle_delivery_workflow(
                    request, {"state": "FAILED", "refusal_receipt": receipt}, **profile
                )
                self.assertEqual(result["state"], "FAILED")
            finally:
                store.close()
            store = EmbodiedMemoryStore(Path(tmp), "a")
            try:
                self.assertEqual(
                    store.distill_attempt_failure(request, receipt, **profile)["detail"],
                    "idempotent replay",
                )
                self.assertEqual(store.status(result["handle"])["state"], "FAILED")
                changed = dict(
                    request, invocation={**request["invocation"], "task_id": "another-task"}
                )
                with self.assertRaises(Conflict):
                    store.distill_attempt_failure(changed, receipt, **profile)
                for retry_receipt in (missing_door, {**receipt, "door_id": "invalid door"}):
                    with self.subTest(retry_receipt=retry_receipt):
                        replay = store.settle_delivery_workflow(
                            request,
                            {
                                "handle": "retry-handle",
                                "state": "FAILED",
                                "refusal_receipt": retry_receipt,
                            },
                            **profile,
                        )
                        self.assertEqual(replay["handle"], result["handle"])
                        self.assertEqual(replay["state"], "FAILED")
                        self.assertEqual(replay["refusal_receipt"], receipt)
                changed_route = dict(
                    request,
                    invocation={**request["invocation"], "parameters": {"route_id": "far_door"}},
                )
                for retry_request, retry_receipt in (
                    (changed, missing_door),
                    (changed_route, missing_door),
                    (request, {**receipt, "door_id": "far_door"}),
                    (changed_route, {**receipt, "door_id": "far_door"}),
                ):
                    with self.subTest(request=retry_request, receipt=retry_receipt):
                        with self.assertRaises(Conflict):
                            store.settle_delivery_workflow(
                                retry_request,
                                {"state": "FAILED", "refusal_receipt": retry_receipt},
                                **profile,
                            )
                self.assertEqual(len(store.discover(SCOPED_FAILURE_PROVIDER_ID)["manifests"]), 1)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
