"""Unit tests for EmbodiedMemoryStore persistence, monotonic age, and export checks."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
