"""Probe high-N measurement windows that the original simultaneous-entry cohort could not reach."""

import fcntl
import json
import os
import resource
import subprocess
import time
from pathlib import Path

from m1_plus_cell import BUILD, OUT, SOURCE, Workload, cal, file_digest, run_one, write_json

ROOT = OUT / "raw/staged-entry"


class StagedWorkload(Workload):
    """Stagger Node process starts and configure enough transport permits above 128."""

    def _launch(self, binary, arguments, name, environment):
        """Space consecutive Node starts by one second while preserving original child limits."""
        if name.startswith("software-") and name != self.ids[0]:
            time.sleep(1)
        if binary == self.controller_binary and len(self.ids) > 128:
            environment = {**environment, "ROBOGUIDE_NODE_CONNECTION_LIMIT": str(len(self.ids))}
        return super()._launch(binary, arguments, name, environment)


def main():
    """Run one diagnostic per missing high-N cohort with independently addressed receipts."""
    with (OUT / "matrix.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status = json.loads((OUT / "STATUS.json").read_text())
        if status["state"] != "complete":
            raise ValueError("The original concurrent-entry matrix is still open")
        manifest = json.loads((OUT / "manifest.json").read_text())
        if any(file_digest(BUILD / name) != h for name, h in manifest["binaries"].items()):
            raise ValueError("The frozen workload binaries changed")
        if Path(os.environ["TMPDIR"]).resolve() != OUT.parent / "tmp":
            raise ValueError("Diagnostic TMPDIR differs from the formal run")
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.sched_setaffinity(0, cal.LOAD)
        groups = json.loads((OUT / "summary.json").read_text())["groups"]
        ROOT.mkdir(exist_ok=True)
        provenance = dict(
            sha=manifest["sha"],
            binaries=manifest["binaries"],
            script_sha=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=SOURCE, text=True
            ).strip(),
            scripts={
                p.name: file_digest(p)
                for p in (
                    Path(__file__),
                    Path(__file__).with_name("m1_plus_cell.py"),
                    Path(__file__).with_name("m1_plus_fixture.py"),
                )
            },
            node_start_spacing_s=1,
            original_connection_limit=128,
            runs=[],
        )
        cases = [
            (g["n"], g["phase"], g["load"], g["policy"])
            for g in groups
            if g["n"] >= 100 and not g["current"]["measured"] and g["current"]["runs"] == 3
        ]
        while cases:
            n, phase, load, policy = cases.pop(0)
            key = f"staged-{phase}-n{n}-{load}-r1-{policy}"
            dest = ROOT / key
            path = dest / "result.json"
            write_json(ROOT / "STATUS.json", dict(state="running", active=key, owner=os.getpid()))
            if not path.exists():
                try:
                    run_one(n, phase, load, 1, policy, key, dest, workload_type=StagedWorkload)
                except RuntimeError as exc:
                    if str(exc) != "cohort did not enroll fresh":
                        raise
                    evidence = max(dest.glob("*/failure.json"), key=lambda p: p.stat().st_mtime_ns)
                    row = dict(
                        key=key,
                        n=n,
                        phase=phase,
                        load=load,
                        rep=1,
                        policy=policy,
                        outcome="entry_failed",
                        health={"passed": False},
                        error=str(exc),
                        evidence=str(evidence.relative_to(OUT)),
                        evidence_sha256=file_digest(evidence),
                    )
                    write_json(path, row)
            row = json.loads(path.read_text())
            if file_digest(OUT / row["evidence"]) != row["evidence_sha256"]:
                raise ValueError(f"Diagnostic evidence differs for {key}")
            if phase == "M1+-B" and row["health"]["passed"] and n in (100, 150):
                extension = (150 if n == 100 else 200, phase, load, policy)
                if extension not in cases:
                    cases.append(extension)
            provenance["runs"].append(row)
            write_json(ROOT / "summary.json", provenance)
            print(key, row["health"], flush=True)
        write_json(ROOT / "STATUS.json", dict(state="complete", completed=len(provenance["runs"])))


if __name__ == "__main__":
    main()
