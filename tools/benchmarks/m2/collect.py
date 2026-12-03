"""Run the release M2 harness in fresh processes and archive its exact provenance."""

import argparse
import hashlib
import json
import os
import platform
import subprocess
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path


def output(*args):
    """Read one provenance value from the checkout or the host."""
    return subprocess.check_output(args, text=True).strip()


def digest(path):
    """Identify a complete artifact by SHA-256."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    """Freeze the source, then archive every row under its original batch identity."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--batches", type=int, default=5)
    parser.add_argument("--rounds-per-batch", type=int, default=24)
    args = parser.parse_args()
    if min(args.batches, args.rounds_per_batch) < 1:
        parser.error("positive batch and round counts required")
    os.chdir(Path(__file__).resolve().parents[3])
    if output("git", "status", "--porcelain", "--untracked-files=normal"):
        parser.error("a clean benchmark checkout is required to identify the measured source")
    sha = output("git", "rev-parse", "HEAD")
    build = output(
        "cargo",
        "build",
        "--locked",
        "--release",
        "-p",
        "orchestration",
        "--example",
        "m2",
        "--message-format=json-render-diagnostics",
    )
    (binary,) = (
        Path(event["executable"])
        for event in map(json.loads, build.splitlines())
        if event["reason"] == "compiler-artifact"
        and event["target"]["name"] == "m2"
        and "example" in event["target"]["kind"]
        and event.get("executable")
    )
    raw = args.destination.resolve() / "raw"
    raw.mkdir(parents=True, exist_ok=False)
    manifest = {
        "git_sha": sha,
        "base_sha": output("git", "merge-base", "origin/main", sha),
        "binary_sha256": digest(binary),
        "batches": args.batches,
        "rounds_per_batch": args.rounds_per_batch,
        "warmup_rounds_per_process": 1,
        "utc_start": datetime.now(UTC).isoformat(),
        "kernel": platform.platform(),
        "cpu": next(
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        ),
        "cpu_affinity": sorted(os.sched_getaffinity(0)),
        "rustc": output("rustc", "-Vv"),
        "profile": "release",
        "paths": {
            k: os.environ.get(k)
            for k in ("TMPDIR", "CARGO_TARGET_DIR", "CARGO_HOME", "SQLITE_TMPDIR")
        },
    }
    for batch in range(args.batches):
        with ExitStack() as stack:
            files = {
                suite: stack.enter_context((raw / f"{suite}-{batch:02d}.jsonl").open("x"))
                for suite in ("deadline", "safety", "compute")
            }
            with subprocess.Popen(
                [binary, str(args.rounds_per_batch), str(batch * args.rounds_per_batch)],
                stdout=subprocess.PIPE,
                text=True,
            ) as child:
                for line in child.stdout:
                    row = json.loads(line)
                    row.update(batch=batch, git_sha=sha)
                    files[row["suite"]].write(json.dumps(row, separators=(",", ":")) + "\n")
                if child.wait():
                    raise RuntimeError(f"M2 worker failed in batch {batch}")
        print(f"Completed batch {batch + 1}/{args.batches}", flush=True)
    manifest.update(
        utc_end=datetime.now(UTC).isoformat(),
        raw_sha256={p.name: digest(p) for p in sorted(raw.glob("*.jsonl"))},
    )
    (raw.parent / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
