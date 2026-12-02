"""Run one frozen M1 workload on private storage and retain its audit evidence."""

import concurrent.futures
import gzip
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import m1_plus_fixture as cal
from check_data_governance_runtime import (
    cpu_percent,
    file_digest,
    fresh_node_receipts,
    percentile,
    proc_sample,
    write_json,
)

SOURCE = Path(__file__).resolve().parents[2]
BUILD = Path(os.environ["CARGO_TARGET_DIR"]) / "release"
OUT = SOURCE.parent / "results_m1_plus"
SCRATCH = Path(os.environ["TMPDIR"])
FLOOR = 2 * 1024**3
TERMINAL_MISSIONS = {"Completed", "Failed", "Cancelled"}
sys.path.insert(0, str(SOURCE / "apps/recovery-tool"))
from roboguide_recovery.controller_values import install_functions  # noqa: E402


def quantiles(values):
    """Compute nearest-rank quantiles and retain the responding sample count."""
    return {"n": len(values), **{f"p{p}": percentile(values, p / 100) for p in (50, 95, 99)}}


def compressed(path, data):
    """Serialize exact raw observations as compressed JSON."""
    with gzip.open(path, "wt", compresslevel=3) as f:
        json.dump(data, f, separators=(",", ":"), allow_nan=False)


def space():
    """Require free capacity on the private workload filesystem."""
    if shutil.disk_usage(SCRATCH).free < FLOOR:
        raise RuntimeError("STOP: SCRATCH free below 2 GiB")


class Workload(cal.Fixture):
    """Measure one authenticated loopback workload and its durable results."""

    def revision(self, node, previous_samples):
        """Change the semantic revision on even-numbered churn sources."""
        return previous_samples + 1 if self.churn and int(node[-3:]) % 2 == 0 else 0

    def _guard(self):
        """Sample allocated blocks and enforce the scratch-space floor."""
        space()
        self.min_free = min(self.min_free, shutil.disk_usage(SCRATCH).free)
        total = 0
        for directory, _, names in os.walk(self.output):
            for name in names:
                try:
                    total += (Path(directory) / name).stat().st_blocks * 512
                except FileNotFoundError:
                    continue
        self.peak = max(self.peak, total)

    def thread_ticks(self):
        """Read CPU ticks per surviving Controller thread."""
        tasks = Path(f"/proc/{self.controller.process.pid}/task")
        result = {}
        for path in tasks.glob("*/stat"):
            try:
                raw = path.read_text()
                fields = raw.rsplit(")", 1)[1].split()
                result[path.parent.name] = [
                    raw.split("(", 1)[1].rsplit(")", 1)[0],
                    int(fields[11]) + int(fields[12]),
                ]
            except FileNotFoundError:
                continue
        return result

    def observation(self):
        """Probe inventory and State and retain errors and exact source identities."""
        row = {"at_ns": time.monotonic_ns(), "threads": self.thread_ticks()}
        for key, url in (
            ("inventory", "/v1/inventory"),
            ("state", "/v1/state/records?object_class=node&object_type=host-status"),
        ):
            try:
                doc, ms = self._json(url)
                if key == "inventory":
                    row["reachable"] = [
                        n["node_id"] for n in doc["nodes"] if n.get("liveness") == "Reachable"
                    ]
                else:
                    row["fresh"] = fresh_node_receipts(doc)
                    row["samples"] = {
                        r["object"]["object_id"]: [
                            r["value"]["value"]["observed_at_ns"],
                            r["value"]["received_at_ms"],
                            r["value"]["sequence"],
                        ]
                        for r in doc["records"]
                    }
                row[key + "_ms"] = ms
            except (ValueError, KeyError, OSError) as e:
                row[key + "_error"] = repr(e)
        if "fresh" in row and "reachable" in row:
            row["all_fresh"] = set(row["reachable"]) == set(row["fresh"]) == set(self.ids)
        return row

    def snapshot(self, db):
        """Collect committed counters, DB and WAL sizes and Controller resources."""
        raw = db.execute(
            "select data_json from telemetry_storage_metrics where singleton=1"
        ).fetchone()[0]
        dbfile = self.output / "controller.sqlite3"
        wal = Path(str(dbfile) + "-wal")
        return dict(
            wall_ns=time.time_ns(),
            mono_ns=time.monotonic_ns(),
            counts=json.loads(raw),
            cpu=proc_sample(self.controller.process.pid),
            threads=self.thread_ticks(),
            db_wal=dbfile.stat().st_size + (wal.stat().st_size if wal.exists() else 0),
        )

    def send_one(self, mid):
        """Record the result or original error of one HTTP submission."""
        start = time.monotonic_ns()
        try:
            receipt = self.submit(mid)
            if receipt["admission"]["mission_id"] != mid:
                raise ValueError("mission admission identity mismatch")
            return receipt
        except Exception as exc:
            return dict(id=mid, begin_ns=start, end_ns=time.monotonic_ns(), error=repr(exc))

    def mission_status(self, mission_id):
        """Read enrolled Mission authority using the authenticated local endpoint."""
        doc, _ = self._json("/v1/missions/" + mission_id)
        if doc.get("mission_id") != mission_id:
            raise ValueError(f"Mission identity mismatch for {mission_id}")
        return doc

    def check_missions(self, pending, submitted, final):
        """Remove only Missions with observed terminal status from outstanding slots."""
        for mission_id, future in list(pending.items()):
            if not future.done():
                continue
            submitted[mission_id] = future.result()
            try:
                doc = self.mission_status(mission_id)
            except (OSError, ValueError):
                continue
            if doc["status"] in TERMINAL_MISSIONS:
                final[mission_id] = doc
                del pending[mission_id]

    def offer(self, t0, stop):
        """Offer at 5-second intervals with at most two unconfirmed terminal Missions."""
        if self.zero:
            return [], {}
        pending = {}
        submitted = {}
        final = {}
        rows = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            for index in range(30):
                scheduled = t0 + index * 5_000_000_000
                if stop.wait(max(0, (scheduled - time.monotonic_ns()) / 1e9)):
                    break
                mission_id = f"m1-{index:04d}"
                self.check_missions(pending, submitted, final)
                if len(pending) >= 2:
                    rows.append(dict(id=mission_id, scheduled_ns=scheduled, over_cap=True))
                else:
                    pending[mission_id] = pool.submit(self.send_one, mission_id)
            if stop.wait(max(0, (t0 + 150_000_000_000 - time.monotonic_ns()) / 1e9)):
                return rows + list(submitted.values()), final
            deadline = time.monotonic() + 30
            while pending and not stop.is_set():
                self.check_missions(pending, submitted, final)
                if time.monotonic() >= deadline:
                    break
                if pending:
                    self._guard()
                    stop.wait(1)
            for mission_id, future in pending.items():
                submitted[mission_id] = future.result()
                try:
                    final[mission_id] = self.mission_status(mission_id)
                except (OSError, ValueError) as exc:
                    final[mission_id] = {"error": repr(exc)}
        return rows + list(submitted.values()), final

    def measure(self, db):
        """Sample the fixed window and join post-drain receipts to source reports."""
        deadline = time.monotonic() + max(60, len(self.ids) * 2)
        enrollment = []
        while True:
            probe = self.observation()
            enrollment.append(
                {
                    k: probe[k]
                    for k in ("at_ns", "reachable", "fresh", "state_error", "inventory_error")
                    if k in probe
                }
            )
            if probe.get("all_fresh") is True:
                break
            self._guard()
            self._alive()
            if time.monotonic() > deadline:
                compressed(self.result / "enrollment.json.gz", enrollment)
                raise RuntimeError("cohort did not enroll fresh")
            time.sleep(0.25)
        t0 = time.monotonic_ns()
        start = t0 + 30_000_000_000
        end = start + 120_000_000_000
        stop = threading.Event()
        samples = self.samples = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            sender = pool.submit(self.offer, t0, stop)
            try:
                for tick in range(151):
                    target = t0 + tick * 1_000_000_000
                    time.sleep(max(0, (target - time.monotonic_ns()) / 1e9))
                    if tick in (30, 150):
                        snap = self.snapshot(db)
                        if tick == 30:
                            before = snap
                        else:
                            after = snap
                    if tick == 150:
                        break
                    if time.monotonic_ns() - target >= 1_000_000_000:
                        continue
                    self._alive()
                    self._guard()
                    row = self.observation()
                    row["tick"] = tick
                    row["db_wal"] = self.snapshot(db)["db_wal"]
                    samples.append(row)
                missions, mission_statuses = sender.result()
            finally:
                stop.set()
        time.sleep(3)
        endpoints = list(self.dispatches)
        attempts = self._json("/v1/execution-attempts")[0]["attempts"]
        owned = {a["execution_id"]: a for a in attempts}
        receipts = {}
        for e in endpoints:
            a = owned.get(e["body"]["attempt_id"])
            if a and a["node_id"] == e["node"]:
                receipts.setdefault(a["mission_id"], []).append(e["mono_ns"])
        observations = {}
        for seq, raw in db.execute(
            "select sequence,payload_json from events where sequence in "
            "(select sequence from controller_v3_events where body_id is not null) "
            "order by sequence"
        ):
            rec = json.loads(raw)["StateRecordObserved"]["record"]
            v = rec["value"]
            if "observed_at_ns" in v:
                observations.setdefault(v["node_id"], []).append(
                    [v["observed_at_ns"], rec["received_at"], rec["sequence"], v["revision"], seq]
                )
        measured = [r for r in samples if 30 <= r["tick"] < 150]
        offered = [r for r in missions if int(r["id"][3:]) >= 6]
        admitted = [m for m in offered if "admission" in m]
        posted = [m for m in offered if "begin_ns" in m]
        port = [(m, min(receipts[m["id"]])) for m in posted if m["id"] in receipts]
        statuses = {a["mission_id"]: a["status"] for a in attempts}
        elapsed = (after["mono_ns"] - before["mono_ns"]) / 1e9
        source_n = required = missing = duplicate = changed = changed_matched = active_sources = 0
        for node, rows in self.source_rows.items():
            saved = {}
            for observed, received, seq, revision, event in observations.get(node, []):
                saved.setdefault((observed, revision), []).append((received, seq, event))
            window = [row for row in rows if before["wall_ns"] <= row["stamp"] < after["wall_ns"]]
            active_sources += bool(window)
            for row in window:
                source_n += 1
                matches = saved.get((row["stamp"], row["revision"]), ())
                if row["revision"]:
                    changed += 1
                    changed_matched += len(matches) == 1
                if self.mode == "baseline" or row["revision"]:
                    required += 1
                    missing += not matches
                    duplicate += len(matches) > 1
        api = {}
        for k in ("inventory", "state"):
            api[k] = quantiles([r[k + "_ms"] for r in measured if k + "_ms" in r])
            api[k]["errors"] = sum(k + "_error" in r for r in measured)
        rates = [
            (after["counts"][k] - before["counts"][k]) / elapsed
            for k in ("appended_events_total", "observation_events_total")
        ]
        recovery_events = []
        for sequence, raw in db.execute(
            "select sequence,payload_json from events where "
            "json_type(payload_json,'$.RuntimeExecutionRecoveryRequired') is not null "
            "order by sequence"
        ):
            recovery_events.append([sequence, json.loads(raw)["RuntimeExecutionRecoveryRequired"]])
        unknown = {a["execution_id"] for a in attempts if a["status"] == "Unknown"}
        unknown.update(event["execution_id"] for _, event in recovery_events)
        compressed(
            self.result / "evidence.json.gz",
            dict(
                source=self.source_rows,
                durable=observations,
                samples=samples,
                missions=missions,
                endpoints=endpoints,
                attempts=attempts,
                recovery_events=recovery_events,
                mission_statuses=mission_statuses,
                before=before,
                after=after,
                start=start,
                end=end,
            ),
        )
        return dict(
            elapsed_s=elapsed,
            unknown_attempt_ids=sorted(unknown),
            control_plane_cpu_seconds=after["cpu"]["cpu_seconds"] - before["cpu"]["cpu_seconds"],
            source_reports=source_n,
            source_reports_s=source_n / elapsed,
            source_timing=dict(
                active_sources=active_sources, source_reports=source_n, seconds=elapsed
            ),
            changed_source_samples=changed,
            changed_exact_matches=changed_matched,
            duplicate_exact_samples=duplicate,
            warmup_fresh_rounds=sum(r.get("all_fresh") is True for r in samples if r["tick"] < 30),
            warmup_rounds=sum(r["tick"] < 30 for r in samples),
            required_exact_samples=required,
            missing_exact_samples=missing,
            events_s=rates[0],
            observations_s=rates[1],
            mb_min=(after["db_wal"] - before["db_wal"]) / elapsed * 60 / 1e6,
            peak_db_wal=max([after["db_wal"], before["db_wal"]] + [r["db_wal"] for r in samples]),
            peak_work=self.peak,
            minimum_free=self.min_free,
            cpu=cpu_percent(before["cpu"], after["cpu"]),
            rss_mib=after["cpu"]["rss_high_water_bytes"] / 2**20,
            api=api,
            api_errors=sum(q["errors"] for q in api.values()),
            node_errors=sum(r.get("all_fresh") is False for r in measured),
            fresh_rounds=sum(r.get("all_fresh") is True for r in measured),
            unknown_rounds=sum("all_fresh" not in r for r in measured),
            missed_probe_ticks=120 - len(measured),
            admission_ms=quantiles([(m["end_ns"] - m["begin_ns"]) / 1e6 for m in admitted]),
            dispatch_ms=quantiles([(t - m["begin_ns"]) / 1e6 for m, t in port]),
            admitted_min=sum((start <= m["end_ns"] < end) for m in missions if "admission" in m)
            / 2,
            dispatch_min=sum((start <= min(v) < end) for v in receipts.values()) / 2,
            offered=len(offered),
            posted=len(posted),
            admitted=len(admitted),
            arrived=len(port),
            post_errors=sum("error" in m for m in posted),
            completed=sum(statuses.get(m["id"]) == "Completed" for m in offered),
            mission_completed=sum(
                mission_statuses.get(m["id"], {}).get("status") == "Completed" for m in offered
            ),
            post_timeouts=sum("timed out" in m.get("error", "") for m in posted),
            over_cap=len(offered) - len(posted),
            undispatched_at_cutoff=sum(
                not any(t < end for t in receipts.get(m["id"], [])) for m in admitted
            ),
        )


def run_one(n, phase, load, rep, policy, key, dest, *, workload_type=Workload):
    """Run one isolated cohort and retain its database and evidence after shutdown."""
    work = Path(tempfile.mkdtemp(dir=SCRATCH, prefix=key + "-"))
    attempt = dest / work.name
    attempt.mkdir(parents=True)
    run = None
    try:
        run = workload_type(
            SimpleNamespace(nodes=n, policy=policy, source=SOURCE, build=BUILD), work, attempt
        )
        run.churn = load == "churn"
        run.zero = phase == "M1+-A"
        run.allowed_cpus = sorted(cal.CONTROL)
        run.start_controller(0)
        run.allowed_cpus = sorted(cal.LOAD)
        run.start_fixture()
        run.nodes()
        affinity = {p.name: sorted(os.sched_getaffinity(p.process.pid)) for p in run.processes}
        if any(
            set(v) != (cal.CONTROL if k.startswith("controller-") else cal.LOAD)
            for k, v in affinity.items()
        ):
            raise RuntimeError("affinity mismatch")
        with closing(sqlite3.connect(f"file:{work}/controller.sqlite3?mode=ro", uri=True)) as db:
            install_functions(db)
            assert db.execute("pragma journal_mode").fetchone()[0] == "wal"
            result = run.measure(db)
        result.update(
            key=key,
            n=n,
            load=load,
            phase=phase,
            mission_rate=0.0 if phase == "M1+-A" else 0.2,
            rep=rep,
            policy=policy,
            evidence=str((attempt / "evidence.json.gz").relative_to(OUT)),
            affinity_verified=True,
        )
        write_json(attempt / "result.json", result)
    except BaseException as e:
        write_json(attempt / "failure.json", dict(error=repr(e), trace=traceback.format_exc()))
        if run:
            compressed(
                attempt / "partial.json.gz",
                dict(
                    source=run.source_rows,
                    endpoints=run.dispatches,
                    samples=getattr(run, "samples", []),
                ),
            )
        raise
    finally:
        if run:
            run.close()
        for artifact in [*work.glob("controller.sqlite3*"), work / "owned-processes.json"]:
            if artifact.exists():
                artifact.rename(attempt / artifact.name)
        for log in work.glob("*.log"):
            if log.stat().st_size:
                shutil.copy(log, attempt / log.name)
        shutil.rmtree(work)
    markers = ("authority writes disabled", "fact acceptance timed out", "lease expired")
    log_counts = dict.fromkeys(markers, 0)
    for path in attempt.glob("*.log"):
        with path.open(errors="replace") as stream:
            for line in stream:
                for marker in markers:
                    log_counts[marker] += marker in line
    result["log_counts"] = log_counts
    result["evidence_sha256"] = file_digest(OUT / result["evidence"])
    result["storage_policy_sha256"] = file_digest(attempt / "telemetry-persistence.json")
    result["health"] = assess_run(result)
    write_json(attempt / "result.json", result)
    write_json(dest / "result.json", result)
    return result


def assess_run(result):
    """Apply per-run first-stage health checks and preserve all denominators."""
    checks = {
        "fresh": result["fresh_rounds"] == 120 and result["warmup_fresh_rounds"] == 30,
        "api": result["api_errors"] == result["missed_probe_ticks"] == 0,
        "sources": result["source_timing"]["active_sources"] == result["n"],
        "durable": result["missing_exact_samples"] == result["duplicate_exact_samples"] == 0,
        "writer": all(
            result["log_counts"][key] == 0
            for key in ("authority writes disabled", "fact acceptance timed out")
        ),
    }
    if result["load"] == "churn":
        checks["churn_changes"] = (
            0 < result["changed_source_samples"] == result["changed_exact_matches"]
        )
    if result["phase"] == "M1+-B":
        checks["missions"] = (
            result["offered"]
            == result["posted"]
            == result["admitted"]
            == result["arrived"]
            == result["mission_completed"]
            == result["completed"]
            == 24
            and result["post_errors"] == 0
            and not result["unknown_attempt_ids"]
        )
    else:
        checks["no_missions"] = result["offered"] == result["arrived"] == 0
    return {"passed": all(checks.values()), **checks}
