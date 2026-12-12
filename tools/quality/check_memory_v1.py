"""Run the offline and loopback Memory V1 cases with independent receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import check_embodied_memory_loop as gate


def _sha256(path: Path) -> str:
    """Identify the exact native executable used without loading it into RAM."""
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def main() -> None:
    """Run isolated checks serially and stop on the first failed or missing receipt."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    for key, exe in (("controller", "integration-server"), ("node", "roboguide-node")):
        parser.add_argument(
            f"--{key}-bin", type=Path, default=gate.REPO_ROOT / "target/debug" / exe
        )
    args = parser.parse_args()
    root = (
        args.output_dir.absolute()
        if args.output_dir
        else Path(tempfile.mkdtemp(prefix="rg-memory-v1-"))
    )
    gate._prepare_output_dir(root)
    print(root, flush=True)
    if not __debug__ or os.environ.get("PYTHONOPTIMIZE") not in {None, "", "0"}:
        raise RuntimeError("memory gates require Python assertions")
    ctrl, node = args.controller_bin.resolve(), args.node_bin.resolve()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(gate.REPO_ROOT / "integrations/robonix-task")
    report: dict[str, Any] = dict(
        commit=subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, cwd=gate.REPO_ROOT
        ).strip(),
        controller_sha256=_sha256(ctrl),
        node_sha256=_sha256(node),
        checks={},
    )
    commands = {
        "mission": [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-rA",
            "mission/tests/test_memory_closeout.py",
            "mission/tests/test_failure_refresh.py",
            "mission/tests/test_passage_planning.py",
            "mission/tests/test_embodied_memory_loop.py",
        ],
        "adapter": [
            "uv",
            "run",
            "--frozen",
            "--with",
            "grpcio==1.71.0",
            "--with",
            "protobuf==5.29.4",
            "python",
            "-m",
            "unittest",
            "discover",
            "-s",
            "integrations/robonix-task/tests",
            "-p",
            "test_delivery.py",
            "-v",
        ],
    }
    scenarios = ("embodied_memory", "crate_experience", "hospital_supply", "memory_service")
    for name in scenarios:
        mode = (
            ["--mode", "deterministic"] if name in ("embodied_memory", "crate_experience") else []
        )
        commands[name] = [
            sys.executable,
            f"tools/quality/check_{name}_loop.py",
            *mode,
            "--controller-bin",
            str(ctrl),
            "--node-bin",
            str(node),
            "--output-dir",
            str(root / name),
        ]
    for name, cmd in commands.items():
        print(f"Running {name}", flush=True)
        with (root / f"{name}.log").open("xb") as log:
            result = subprocess.run(
                cmd,
                cwd=gate.REPO_ROOT,
                env=env if name == "adapter" else None,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
            )
        receipt: dict[str, Any] = dict(exit_code=result.returncode, log=f"{name}.log")
        report["checks"][name] = receipt
        if result.returncode == 0 and name in scenarios:
            path = root / name / "gate-result.json"
            evidence = json.loads(path.read_bytes())
            if name == "embodied_memory":
                assert evidence["status"] == "passed" and len(evidence["cases"]) == 6
            elif name == "crate_experience":
                assert len(evidence["cases"]) == 4 and evidence["stale_misuse_count"] == 0
            elif name == "hospital_supply":
                assert len(evidence["cases"]) == 6
            else:
                assert evidence["dispatches"] == 3 and evidence["revoked_status"] == "Blocked"
            receipt.update(path=str(path.relative_to(root)), sha256=_sha256(path))
        (root / "progress.json").write_text(json.dumps(report, indent=2))
        result.check_returncode()
    report["status"] = "passed"
    (root / "gate-result.json").write_text(json.dumps(report, indent=2) + "\n")
    print("Memory V1 checks passed", flush=True)


if __name__ == "__main__":
    main()
