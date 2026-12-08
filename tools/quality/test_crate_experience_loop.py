"""CLI output ownership checks for the crate gate."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("symlink", [False, True])
def test_crate_gate_preserves_existing_directory(tmp_path: Path, symlink: bool) -> None:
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
            "tools/quality/check_crate_experience_loop.py",
            "--output-dir",
            str(entry),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and ("symlinked" if symlink else "non-empty") in result.stderr
    assert marker.read_text() == "original"
