"""Output ownership checks shared by delivery and service memory gates."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "gate", ["crate_experience_loop", "hospital_supply_loop", "memory_service_loop", "memory_v1"]
)
@pytest.mark.parametrize("symlink", [False, True])
def test_crate_gate_preserves_existing_directory(tmp_path: Path, symlink: bool, gate: str) -> None:
    """Reject existing content or a link before starting any simulation."""
    target = tmp_path / "existing"
    target.mkdir()
    entry = tmp_path / "link" if symlink else target
    if symlink:
        entry.symlink_to(target, target_is_directory=True)
    marker = target / "historical"
    marker.write_text("original")
    result = subprocess.run(
        [
            sys.executable,
            f"tools/quality/check_{gate}.py",
            "--output-dir",
            str(entry),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and ("symlinked" if symlink else "non-empty") in result.stderr
    assert marker.read_text() == "original"
