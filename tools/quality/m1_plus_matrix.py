"""Run the paired M1+ capacity matrix on /data. Resume using verified cell receipts.

Set TMPDIR and CARGO_TARGET_DIR to codex-runs/tmp and codex-runs/cargo-target-m1plus.
Run with --baseline pointing at the frozen M1_scalability archive and --sha set to
the exact Controller/Node commit. Only benchmark scripts may differ from that commit.
"""

import argparse
import fcntl
import json
import os
import platform
import resource
import subprocess
import sys
import time
from pathlib import Path

from m1_plus_cell import BUILD, OUT, SCRATCH, SOURCE, cal, file_digest, run_one, write_json

POLICIES = ("baseline", "slimmed")
A, B = "M1+-A", "M1+-B"


def command(*args):
    """Capture a checked provenance command from the selected checkout."""
    return subprocess.check_output(args, cwd=SOURCE, text=True).strip()


def preflight(sha, baseline):
    """Freeze a locked release build, baseline files and filesystem/CPU provenance."""
    root = Path("/data/workspace/codex-runs")
    for path in (SOURCE, BUILD, SCRATCH, OUT, Path(os.environ["CARGO_HOME"])):
        if not path.resolve().is_relative_to(root) or root.stat().st_dev == Path("/").stat().st_dev:
            raise ValueError(f"Expected an isolated /data path: {path}")
    if SCRATCH != root / "tmp" or BUILD.parent != root / "cargo-target-m1plus":
        raise ValueError("TMPDIR or CARGO_TARGET_DIR differs from the experiment protocol")
    subprocess.run(["git", "merge-base", "--is-ancestor", "9cec5d85", sha], cwd=SOURCE, check=True)
    subprocess.run(
        [
            "git",
            "diff",
            "--exit-code",
            sha,
            "--",
            ".",
            ":(exclude)tools/quality/m1_plus_*.py",
            ":(exclude)tools/quality/m1_staged_entry.py",
        ],
        cwd=SOURCE,
        check=True,
    )
    bins = ("integration-server", "roboguide-node")
    subprocess.run(
        ["cargo", "build", "--locked", "--release", "--bin", bins[0], "--bin", bins[1], "-j", "8"],
        cwd=SOURCE,
        check=True,
    )
    manifest = dict(
        sha=command("git", "rev-parse", sha),
        binaries={b: file_digest(BUILD / b) for b in bins},
        workload_scripts={
            p.name: file_digest(p)
            for p in Path(__file__).parent.glob("m1_plus_*.py")
            if p.name != "m1_plus_report.py"
        },
        rustc=command("rustc", "-Vv"),
        kernel=platform.release(),
        storage=command("findmnt", "-T", str(SCRATCH), "-no", "SOURCE,FSTYPE"),
        devices=command("lsblk", "-dno", "NAME,MODEL,ROTA"),
        baseline=str(baseline.resolve()),
        baseline_files={
            p: file_digest(baseline / p) for p in ("raw/M1-A/summary.json", "raw/M1-B/summary.json")
        },
        controller_cpus=sorted(cal.CONTROL),
        load_cpus=sorted(cal.LOAD),
        warmup_s=30,
        measurement_s=120,
        max_outstanding=2,
    )
    path = OUT / "manifest.json"
    if path.exists() and json.loads(path.read_text()) != manifest:
        raise ValueError("Existing experiment provenance differs")
    write_json(path, manifest)
    return manifest


def main():
    """Run serial cells, preserving failed enrollment and conditional extension decisions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--baseline", required=True, type=Path)
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    OUT.mkdir(exist_ok=True)
    with (OUT / "matrix.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = preflight(args.sha, args.baseline)
        os.sched_setaffinity(0, cal.LOAD)
        rows = []
        state = dict(
            state="running", sha=manifest["sha"], owner=os.getpid(), completed=0, skipped=[]
        )
        phases = [(A, n, "steady") for n in (2, 10, 25, 50, 100, 200)]
        phases += [(A, 100, "churn")]
        phases += [(B, n, "steady") for n in (2, 10, 25, 50, 100, 150, 200)]
        try:
            for phase, n, load in phases:
                policies = POLICIES
                if phase == B and n > 100:
                    previous = 100 if n == 150 else 150
                    policies = [
                        p
                        for p in POLICIES
                        if sum(
                            r["health"]["passed"]
                            for r in rows
                            if (r["phase"], r["n"], r["policy"]) == (B, previous, p)
                        )
                        == 3
                    ]
                    state["skipped"].extend(
                        [
                            dict(phase=B, n=n, policy=p, previous_n=previous)
                            for p in POLICIES
                            if p not in policies
                        ]
                    )
                for rep in range(1, 4):
                    for policy in policies if rep % 2 else policies[::-1]:
                        key = f"{phase}-n{n}-{load}-r{rep}-{policy}"
                        dest = OUT / "raw" / key
                        state.update(active=key, cell_started_unix=time.time())
                        write_json(OUT / "STATUS.json", state)
                        path = dest / "result.json"
                        if path.exists():
                            row = json.loads(path.read_text())
                            if file_digest(OUT / row["evidence"]) != row["evidence_sha256"]:
                                raise ValueError(f"Evidence hash differs for {key}")
                        else:
                            try:
                                row = run_one(n, phase, load, rep, policy, key, dest)
                            except RuntimeError as exc:
                                if str(exc) != "cohort did not enroll fresh":
                                    raise
                                evidence = max(
                                    dest.glob("*/failure.json"), key=lambda p: p.stat().st_mtime_ns
                                )
                                row = dict(
                                    key=key,
                                    phase=phase,
                                    n=n,
                                    load=load,
                                    rep=rep,
                                    policy=policy,
                                    outcome="entry_failed",
                                    health={"passed": False},
                                    error=str(exc),
                                    evidence=str(evidence.relative_to(OUT)),
                                    evidence_sha256=file_digest(evidence),
                                )
                                write_json(path, row)
                        rows.append(row)
                        print(key, row["health"], flush=True)
                        state.update(completed=len(rows), active=None)
                        write_json(OUT / "STATUS.json", state)
            subprocess.run(
                [sys.executable, str(Path(__file__).with_name("m1_plus_report.py")), str(OUT)],
                check=True,
            )
            state.update(state="complete")
        except BaseException as exc:
            state.update(state="interrupted", error=repr(exc))
            raise
        finally:
            write_json(OUT / "STATUS.json", state)


if __name__ == "__main__":
    main()
