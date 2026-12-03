"""Regression checks for the archived M2 denominators, provenance and analysis design."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from analyze import check_safety, paired_hit_interval
from collect import executable_from_artifacts


def valid_safety():
    """Return one original fake execution joined to a positive occupation interval."""
    task = {"mission_id": "original", "task_id": "work"}
    return {
        "attempts": [{"attempt": "one", "node": "a", "task": task}],
        "starts": [
            {
                "attempt": "one",
                "node": "a",
                "intent": task,
                "station": "station",
                "entered_ms": 0,
                "exits_ms": 5,
            }
        ],
        "original_node": "a",
        "original_task": task,
        "original_attempt": "one",
        "simulated_start_count": 1,
        "runtime_attempt_count": 1,
        "duplicate_attempts": 0,
        "duplicate_starts": 0,
        "spatial_violation_count": 0,
    }


@pytest.mark.parametrize(
    "fault", ["empty", "absent", "duplicate", "zero_length", "wrong_node", "wrong_task"]
)
def test_invalid_original_occupancy_excluded(fault):
    """A corrupt or absent original observation cannot enter the valid denominator."""
    row = valid_safety()
    check_safety(row)
    if fault == "empty":
        row.update(attempts=[], starts=[], simulated_start_count=0, runtime_attempt_count=0)
    elif fault == "absent":
        row["starts"][0]["entered_ms"] = 1
    elif fault == "duplicate":
        for name in ("starts", "attempts"):
            row[name].append(deepcopy(row[name][0]))
    elif fault == "zero_length":
        row["starts"][0]["exits_ms"] = 0
    elif fault == "wrong_node":
        row["starts"][0]["node"] = row["attempts"][0]["node"] = "b"
    else:
        row["original_task"]["mission_id"] = "other"
    with pytest.raises(ValueError):
        check_safety(row)


def test_unique_compiler_artifact_matches_package_and_target(tmp_path):
    """A same-named example from another package cannot identify the measured binary."""

    def event(package, kind, path):
        return json.dumps(
            {
                "reason": "compiler-artifact",
                "package_id": package,
                "target": {"name": "m2", "kind": [kind]},
                "executable": str(path),
            }
        )

    binary = tmp_path / "custom-target" / "actual"
    build = "\n".join(
        [
            event("other", "example", "x"),
            event("ours", "test", "y"),
            event("ours", "example", binary),
        ]
    )
    assert executable_from_artifacts(build, "ours") == binary
    with pytest.raises(ValueError):
        executable_from_artifacts(build + "\n" + event("ours", "example", Path("other")), "ours")


def test_paired_queue_intervals_are_labelled_by_sampling_design():
    """The exact paired difference is independent of the design label."""
    rows = [
        {"round": i, "arm": arm, "tight": j < 2, "deadline_hit": arm == "edf" and j == 0}
        for i in range(3)
        for arm in ("edf", "fifo")
        for j in range(6)
    ]
    fixed, seeded = (
        paired_hit_interval(rows, design) for design in ("fixed-cohort", "seeded-paired-queues")
    )
    assert fixed["delta_pp"] == seeded["delta_pp"] == pytest.approx(100 / 6)
    assert fixed["by_scenario_delta_pp"] == {"tight": 50, "loose": 0}
    assert (
        "fixed_queue_resample_percentiles_pp" in fixed and "seeded_queue_bootstrap_95_pp" in seeded
    )
