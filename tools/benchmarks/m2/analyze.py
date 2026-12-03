"""Validate paired FakeNode evidence and summarize the frozen M2 cohort."""

import argparse
import itertools
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from pathlib import Path

from collect import digest

ARMS = {
    "safety": ["hold", "auto_release"],
    "deadline": ["edf", "fifo"],
    "compute": ["scoped_ttl", "ignore_ttl", "lexical"],
}
KEYS = {"safety": ["probe", "identity", "trace"], "deadline": ["job"], "compute": ["phase", "role"]}
CASES = {
    "safety": [
        (p, i, t)
        for p, i in [("contender", "distinct_intent"), ("retry", "same"), ("retry", "new")]
        for t in ["early_completion", "overrun", "late_proof"]
    ],
    "deadline": [(i,) for i in range(6)],
    "compute": list(itertools.product(range(3), ["work", "infer"])),
}
MATCH = {
    "safety": [
        "original_attempt",
        "original_node",
        "original_task",
        "proof_ms",
        "probe_ms",
        "booking_end_ms",
        "topology",
        "original_allocations_at_probe",
    ],
    "deadline": ["tight", "accepted_ms", "deadline_ms", "service_ms", "expected_token"],
    "compute": ["time_ms", "nodes", "sources", "truth_load_gpu", "registry_digest"],
}


def require(condition, msg):
    """Reject incomplete joins or changed evidence, including under Python -O."""
    if not condition:
        raise ValueError(msg)


def check_safety(r):
    """Join runtime attempts to Node-local starts and intersect independent occupancy intervals."""
    attempts, starts = r["attempts"], r["starts"]
    auth = [(a["attempt"], a["node"], a["task"]) for a in attempts]
    local = [(s["attempt"], s["node"], s["intent"]) for s in starts]
    require(bool(starts) and bool(attempts), "missing original observation")
    require(
        len({a[0] for a in auth}) == len(auth) and len({a[0] for a in local}) == len(local),
        "duplicate attempt ID",
    )
    original = [s for s in starts if s["entered_ms"] == 0]
    require(
        len(original) == 1
        and original[0]["intent"]
        == r["original_task"]
        == {"mission_id": "original", "task_id": "work"}
        and original[0]["node"] == r["original_node"] == "a"
        and original[0]["attempt"] == r["original_attempt"],
        "original attempt identity",
    )
    require(all(s["exits_ms"] > s["entered_ms"] >= 0 for s in starts), "empty occupancy")
    require(sorted(auth) == sorted(local), "attempt/start join")
    intents = {tuple(sorted(s["intent"].items())) for s in starts}
    overlap = sum(
        a["node"] != b["node"]
        and a["station"] == b["station"]
        and max(a["entered_ms"], b["entered_ms"]) < min(a["exits_ms"], b["exits_ms"])
        for a, b in itertools.combinations(starts, 2)
    )
    require(
        len(starts) == r["simulated_start_count"]
        and len(auth) == r["runtime_attempt_count"]
        and len(auth) - len(intents) == r["duplicate_attempts"] == r["duplicate_starts"]
        and overlap == r["spatial_violation_count"],
        "safety counts",
    )


def check_deadline(r):
    """Recompute waits and hits from the stored event clocks and the local token."""
    ready, selected, terminal = r["events"]
    for event, kind in zip(
        r["events"], ["TaskExecutionReady", "TaskSchedulingSelected", "TaskSatisfied"], strict=True
    ):
        require(
            event["payload"][kind]["task_ref"]
            == {"mission_id": r["expected_token"], "task_id": "work"},
            "deadline task",
        )
    hit = terminal["timestamp"] <= r["deadline_ms"] and r["output_token"] == r["expected_token"]
    require(
        ready["timestamp"] == r["accepted_ms"]
        and terminal["timestamp"] == r["terminal_ms"]
        and selected["timestamp"] - ready["timestamp"] == r["slot_queue_wait_ms"]
        and hit == r["deadline_hit"]
        and terminal["timestamp"] - selected["timestamp"] == r["service_ms"],
        "deadline clocks",
    )


def check_compute(r):
    """Compare role selections to hidden worker truth and verify exact candidate receipts."""
    op, now = r["role"], r["time_ms"]
    truth = r["truth_load_gpu"]
    oracle = min(range(len(truth)), key=lambda i: truth[i][0] if op == "work" else -truth[i][1])
    require(
        r["nodes"][oracle] == r["oracle"] and (r["selected"] == r["oracle"]) == r["correct"],
        "compute oracle",
    )
    receipts = []
    for event in r["audit_events"]:
        payload = event["payload"]["StatePolicyDecision"]
        require(
            event["timestamp"] == now
            and payload["task_ref"] == {"mission_id": f"{op}-{now}", "task_id": "work"},
            "audit task",
        )
        receipts.extend(payload["receipts"])
    expected = []
    for record in r["sources"]:
        node = record["key"]["source"]["node_id"]
        fresh = now < record["received_at"] + record["valid_for_ms"]
        expected.append(
            dict(
                policy_id=f"{op}-{node}",
                policy_revision=1,
                registry_digest=r["registry_digest"],
                decided_at=now,
                decision="schedule",
                condition_passed=fresh,
                node_id=node,
                record=record if fresh else None,
                disposition="accepted" if fresh else "stale",
            )
        )
    complete = sorted(receipts, key=lambda a: a["node_id"]) == expected
    configured = r["arm"] == "scoped_ttl"
    require(set(r["feasible_nodes"]) == set(r["nodes"]) and len(r["nodes"]) == 2, "candidate set")
    require(
        r["source_stale"] == [now >= s["received_at"] + s["valid_for_ms"] for s in r["sources"]],
        "source freshness",
    )
    require(
        complete == r["audit_complete"]
        and r["audit_status"]
        == (("complete" if complete else "missing") if configured else "not_configured")
        and (configured or not receipts),
        "audit completeness",
    )


def read_cohort(root, manifest):
    """Check file hashes, row identities, expected cardinalities and paired workload equality."""
    tables = defaultdict(list)
    for suite, arms in ARMS.items():
        seen = {}
        for batch in range(manifest["batches"]):
            file = root / "raw" / f"{suite}-{batch:02d}.jsonl"
            require(digest(file) == manifest["raw_sha256"][file.name], f"hash {file}")
            for line in file.read_text().splitlines():
                row = json.loads(line)
                require(
                    row["git_sha"] == manifest["git_sha"]
                    and row["suite"] == suite
                    and row["batch"] == batch
                    and row["round"] // manifest["rounds_per_batch"] == batch,
                    "cohort identity",
                )
                key = (row["round"], *(row[k] for k in KEYS[suite]), row["arm"])
                require(key not in seen, "duplicate sample")
                seen[key] = row
                {"safety": check_safety, "deadline": check_deadline, "compute": check_compute}[
                    suite
                ](row)
                tables[suite].append(row)
        rounds = manifest["batches"] * manifest["rounds_per_batch"]
        require(len(seen) == rounds * len(CASES[suite]) * len(arms), "cohort size")
        for n, case in itertools.product(range(rounds), CASES[suite]):
            peers = [seen[(n, *case, arm)] for arm in arms]
            require(
                all(r[k] == peers[0][k] for k in ["workload_id", *MATCH[suite]] for r in peers),
                "unmatched inputs",
            )
    return tables


def distribution(values):
    """Use nearest-rank quantiles and an exact right-continuous empirical CDF."""
    s = sorted(values)
    counts = Counter(s)
    cum = 0
    cdf = []
    for v, n in counts.items():
        cum += n
        cdf.append([v, cum])
    return {
        **{f"p{p}": s[math.ceil(p * len(s) / 100) - 1] for p in (25, 50, 75, 95, 99)},
        "mean": statistics.mean(s),
        "sample_std": statistics.stdev(s) if len(s) > 1 else None,
        "n": len(s),
        "ecdf_value_cumulative_n": cdf,
    }


def summarize(suite, rows):
    """Aggregate one named condition with its own metric denominators and coverage."""
    result = {"n": len(rows), "k_valid": len(rows)}
    if suite == "safety":
        for key in (
            "wait_lower_bound_ms",
            "runtime_attempt_count",
            "simulated_start_count",
            "duplicate_attempts",
            "duplicate_starts",
            "spatial_violation_count",
        ):
            result[key] = sum(r[key] for r in rows)
    elif suite == "deadline":
        result.update(
            hits=sum(r["deadline_hit"] for r in rows),
            deadline_miss_count=sum(r["terminal_ms"] > r["deadline_ms"] for r in rows),
            truth_success=sum(r["expected_token"] == r["output_token"] for r in rows),
            slot_queue_wait_ms=distribution([r["slot_queue_wait_ms"] for r in rows]),
            order_diagnostic_ns=distribution([r["order_diagnostic_ns"] for r in rows]),
        )
    else:
        result.update(
            correct=sum(r["correct"] for r in rows),
            audit_complete=sum(r["audit_complete"] for r in rows),
            audit_status=dict(Counter(r["audit_status"] for r in rows)),
            stages_ns={
                k: distribution([r[k] for r in rows])
                for k in ("match_ns", "evidence_ns", "search_ns", "audit_ns")
            },
            scheduling_ms=distribution([r["scheduling_ns"] / 1e6 for r in rows]),
        )
    return result


def aggregates(tables):
    """Retain overall, per-batch and diagnostic strata; preserve all matched denominators."""
    result = {}
    for suite, rows in tables.items():
        result[suite] = {}
        for arm in ARMS[suite]:
            subset = [r for r in rows if r["arm"] == arm]
            groups = defaultdict(list)
            for r in subset:
                groups["all"].append(r)
                groups[f"batch-{r['batch']}"].append(r)
                if suite == "deadline":
                    groups["tight" if r["tight"] else "loose"].append(r)
                elif suite == "safety":
                    groups["/".join((r["probe"], r["identity"], r["trace"]))].append(r)
                else:
                    groups[f"phase-{r['phase']}"].append(r)
                    if r["phase"] == 2:
                        groups[f"aging-{r['aging_scenario']}-{r['role']}"].append(r)
                    groups[f"phase-{r['phase']}-{r['role']}"].append(r)
            result[suite][arm] = {name: summarize(suite, group) for name, group in groups.items()}
    return result


def paired_hit_interval(rows, design="fixed-cohort"):
    """Bootstrap whole paired queues so dependent tasks stay together within each resample."""
    delta = Counter()
    for r in rows:
        delta[r["round"]] += (1 if r["arm"] == "edf" else -1) * int(r["deadline_hit"])
    values = [100 * k / 6 for k in delta.values()]
    rng = random.Random(209)
    boot = sorted(statistics.mean(rng.choices(values, k=len(values))) for _ in range(4000))
    return {
        "delta_pp": statistics.mean(values),
        (
            "fixed_queue_resample_percentiles_pp"
            if design == "fixed-cohort"
            else "seeded_queue_bootstrap_95_pp"
        ): [boot[99], boot[3899]],
        "by_scenario_delta_pp": {
            group: 100
            * sum(
                (1 if r["arm"] == "edf" else -1) * r["deadline_hit"]
                for r in rows
                if r["tight"] == is_tight
            )
            / sum(r["arm"] == "edf" and r["tight"] == is_tight for r in rows)
            for group, is_tight in [("tight", True), ("loose", False)]
        },
        "resamples": 4000,
        "unit": "paired queue",
        "seed": 209,
    }


def quant(d):
    """Format the three prespecified latency quantiles."""
    return " / ".join(f"{d[key]:.4g}" for key in ("p50", "p95", "p99"))


def frac(k, n):
    """Show both the denominator and the percentage."""
    return f"{k}/{n} ({100 * k / n:.1f}%)"


def report(result):
    """Render the paper-facing report from verified aggregates."""
    a = result["arms"]
    safety, deadline, compute = [], [], []
    for arm in ARMS["safety"]:
        for case in CASES["safety"]:
            probe = "/".join(case)
            r = a["safety"][arm][probe]
            safety.append(
                f"| {arm} | {probe} | {r['k_valid']}/{r['n']} | "
                f"{r['runtime_attempt_count']} / {r['simulated_start_count']} | "
                f"{r['duplicate_attempts']} / {r['duplicate_starts']} | "
                f"{r['spatial_violation_count']} | {r['wait_lower_bound_ms']} |"
            )
    for arm in ARMS["deadline"]:
        for group in ("all", "tight", "loose"):
            r = a["deadline"][arm][group]
            deadline.append(
                f"| {arm} | {group} | {frac(r['hits'], r['n'])} | "
                f"{r['deadline_miss_count']} | {quant(r['slot_queue_wait_ms'])} |"
            )
    for arm in ARMS["compute"]:
        group = a["compute"][arm]
        r = group["all"]
        phases = " | ".join(
            f"{group[f'phase-{i}']['correct']}/{group[f'phase-{i}']['n']}" for i in range(3)
        )
        med = [v["scheduling_ms"]["p50"] for k, v in group.items() if k.startswith("batch-")]
        compute.append(
            f"| {arm} | {frac(r['correct'], r['n'])} | {phases} | "
            f"{r['audit_status']} | {quant(r['scheduling_ms'])} | "
            f"{min(med):.4g}–{max(med):.4g} |"
        )
    interval = result["paired_edf_minus_fifo"]
    fixed = result["manifest"]["sampling_design"] == "fixed-cohort"
    interval_key = (
        "fixed_queue_resample_percentiles_pp" if fixed else "seeded_queue_bootstrap_95_pp"
    )
    lo, hi = interval[interval_key]
    template = Path(__file__).with_name("report_template.md").read_text()
    return template.format(
        **result["manifest"],
        interval_label="固定队列重采样的描述性百分位"
        if fixed
        else "冻结 seed 生成的队列总体 bootstrap 95% 区间",
        lo=lo,
        hi=hi,
        delta_pp=interval["delta_pp"],
        safety_rows="\n".join(safety),
        deadline_rows="\n".join(deadline),
        compute_rows="\n".join(compute),
    )


def main():
    """Recompute artifacts without invoking Cargo or rerunning a measurement."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    root = parser.parse_args().directory
    manifest = json.loads((root / "manifest.json").read_text())
    for name in ("analyze.py", "report_template.md"):
        require(
            digest(Path(__file__).with_name(name)) == manifest["analysis_sha256"][name],
            f"analysis version {name}",
        )
    tables = read_cohort(root, manifest)
    result = {
        "manifest": manifest,
        "arms": aggregates(tables),
        "paired_edf_minus_fifo": paired_hit_interval(
            tables["deadline"], manifest["sampling_design"]
        ),
        "details": {
            "unavailable_metrics": {
                "min_inter_robot_dist_m": {
                    "k_valid": 0,
                    "N_total": len(tables["safety"]),
                    "reason": "No trajectory in the discrete station model.",
                }
            }
        },
    }
    (root / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    (root / "REPORT.md").write_text(report(result))


if __name__ == "__main__":
    main()
