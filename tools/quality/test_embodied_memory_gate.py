"""Safety tests for embodied memory gate output directory ownership."""

from __future__ import annotations

from pathlib import Path

import pytest
from check_embodied_memory_loop import _prepare_output_dir, run_gate


def test_prepare_output_dir_refuses_nonempty_dir_and_preserves_existing_files(
    tmp_path: Path,
) -> None:
    """An existing non-empty output directory must raise without deleting historical data."""
    existing = tmp_path / "historical-experiment"
    existing.mkdir()
    sentinel = existing / "results.json"
    sentinel.write_text('{"preserved": true}', encoding="utf-8")

    with pytest.raises(RuntimeError, match="non-empty output directory"):
        _prepare_output_dir(existing)
    assert sentinel.exists()
    assert sentinel.read_text(encoding="utf-8") == '{"preserved": true}'

    with pytest.raises(RuntimeError, match="non-empty output directory"):
        run_gate("deterministic", existing, tmp_path / "controller", tmp_path / "node", None)
    assert sentinel.exists()
    assert sentinel.read_text(encoding="utf-8") == '{"preserved": true}'


def test_prepare_output_dir_refuses_symlink_and_regular_file(tmp_path: Path) -> None:
    """Symlinked paths and regular files must never be reused or removed as output directories."""
    target = tmp_path / "real-empty"
    target.mkdir()
    link = tmp_path / "link-out"
    link.symlink_to(target)
    with pytest.raises(RuntimeError, match="symlinked output directory"):
        _prepare_output_dir(link)

    regular = tmp_path / "not-a-dir.txt"
    regular.write_text("keep", encoding="utf-8")
    with pytest.raises(RuntimeError, match="non-empty output directory"):
        _prepare_output_dir(regular)
    assert regular.read_text(encoding="utf-8") == "keep"


def test_prepare_output_dir_creates_absent_and_accepts_empty_dir(tmp_path: Path) -> None:
    """Absent directories are created privately and existing empty directories are accepted."""
    fresh = tmp_path / "nested" / "fresh-run"
    _prepare_output_dir(fresh)
    assert fresh.is_dir()

    empty = tmp_path / "empty-run"
    empty.mkdir()
    _prepare_output_dir(empty)
    assert empty.is_dir()
