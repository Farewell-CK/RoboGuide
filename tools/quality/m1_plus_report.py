"""Verify retained M1+ receipts and compare policy-matched cells with frozen M1."""

import argparse
import gzip
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median

from check_data_governance_runtime import file_digest, write_json

BASE_SHA = "d44a75282c1c93b38d59604043731511bb31f411"
POLICIES = ("baseline", "slimmed")
METRICS = {
    "obs_write_per_sec": "observations_s",
    "db_wal_mb_per_min": "mb_min",
    "source_reports_s": "source_reports_s",
    "inventory_p95_ms": "api.inventory.p95",
    "state_p95_ms": "api.state.p95",
    "peak_rss_mib": "rss_mib",
    "cpu_pct_one_core": "cpu",
    **{
        f"{kind}_p{p}_ms": f"{field}.p{p}"
        for kind, field in (("admission", "admission_ms"), ("arrival", "dispatch_ms"))
        for p in (50, 95, 99)
    },
}


def read(path):
    """Load a local JSON receipt."""
    return json.loads(path.read_text())


def gap(a, b):
    """Express source-rate differences as a percentage of the two-rate mean."""
    return 200 * abs(a - b) / (a + b) if a + b else None


def audit(root, row):
    """Reconcile a run with exact source, SQL counters, Mission states and endpoint receipts."""
    path = root / row["evidence"]
    if file_digest(path) != row["evidence_sha256"]:
        raise ValueError(f"Changed evidence: {path}")
    if row.get("outcome") == "entry_failed":
        enrollment = path.parent / "enrollment.json.gz"
        with gzip.open(enrollment, "rt") as stream:
            attempts = json.load(stream)
        row["entry"] = dict(
            probes=len(attempts),
            max_fresh=max((len(a["fresh"]) for a in attempts if "fresh" in a), default=None),
            max_reachable=max(
                (len(a["reachable"]) for a in attempts if "reachable" in a), default=None
            ),
            state_errors=sum("state_error" in a for a in attempts),
            inventory_errors=sum("inventory_error" in a for a in attempts),
            enrollment_sha256=file_digest(enrollment),
        )
        return
    assert read(path.parent / "result.json") == row
    assert (path.parent / "controller.sqlite3").is_file()
    assert file_digest(path.parent / "telemetry-persistence.json") == row["storage_policy_sha256"]
    with gzip.open(path, "rt") as stream:
        e = json.load(stream)
    src = [
        (n, v["stamp"], v["revision"])
        for n, vv in e["source"].items()
        for v in vv
        if e["before"]["wall_ns"] <= v["stamp"] < e["after"]["wall_ns"]
    ]
    changed = [v for v in src if v[2]]
    durable = defaultdict(int)
    for node, samples in e["durable"].items():
        for stamp, _, _, rev, _ in samples:
            durable[node, stamp, rev] += 1
    assert len(src) == row["source_reports"]
    assert len(changed) == row["changed_source_samples"]
    assert sum(durable[v] == 1 for v in changed) == row["changed_exact_matches"]
    elapsed = (e["after"]["mono_ns"] - e["before"]["mono_ns"]) / 1e9
    assert math.isclose(
        row["observations_s"],
        (
            e["after"]["counts"]["observation_events_total"]
            - e["before"]["counts"]["observation_events_total"]
        )
        / elapsed,
    )
    assert math.isclose(
        row["mb_min"], (e["after"]["db_wal"] - e["before"]["db_wal"]) / elapsed * 60 / 1e6
    )
    offered = {m["id"] for m in e["missions"] if int(m["id"][3:]) >= 6}
    assert len(offered) == row["offered"] == (24 if row["phase"] == "M1+-B" else 0)
    assert row["mission_completed"] == sum(
        e["mission_statuses"].get(m, {}).get("status") == "Completed" for m in offered
    )
    unknown = {v["execution_id"] for v in e["attempts"] if v["status"] == "Unknown"}
    unknown.update(v["execution_id"] for _, v in e["recovery_events"])
    assert set(row["unknown_attempt_ids"]) == unknown
    assert row["rss_mib"] == e["after"]["cpu"]["rss_high_water_bytes"] / 2**20
    row["control_plane_memory_bytes"] = e["after"]["cpu"]["rss_high_water_bytes"]
    row["obs_write_per_sec"] = row["observations_s"]
    row["db_wal_mb_per_min"] = row["mb_min"]
    row["semantic_change_recall"] = row["changed_exact_matches"] / len(changed) if changed else None
    row["changed_source_nodes"] = len({n for n, _, _ in changed})
    row["unknown_measured_attempts"] = len(
        {v["execution_id"] for v in e["attempts"] if v["mission_id"] in offered} & unknown
    )


def summarize(rows):
    """Use medians of per-run estimates and retain every denominator and missing run."""
    measured = [r for r in rows if "elapsed_s" in r]
    group = dict(
        runs=len(rows), measured=len(measured), healthy=sum(r["health"]["passed"] for r in rows)
    )
    for name, key in METRICS.items():
        points = []
        for row in measured:
            value = row
            for part in key.split("."):
                value = value[part]
            if value is not None:
                points.append(value)
        group[name] = median(points) if points else None
    for field in (
        "changed_source_samples",
        "changed_exact_matches",
        "fresh_rounds",
        "api_errors",
        "offered",
        "posted",
        "admitted",
        "arrived",
        "mission_completed",
        "post_errors",
    ):
        group[field] = sum(r[field] for r in measured)
    group["semantic_change_recall"] = (
        group["changed_exact_matches"] / group["changed_source_samples"]
        if group["changed_source_samples"]
        else None
    )
    group["completion_rate"] = (
        group["mission_completed"] / group["offered"] if group["offered"] else None
    )
    if measured and all("unknown_attempt_ids" in r for r in measured):
        group["unknown_attempts_including_warmup"] = sum(
            len(r["unknown_attempt_ids"]) for r in measured
        )
        group["unknown_attempts_measured"] = sum(r["unknown_measured_attempts"] for r in measured)
    return group


def number(x):
    """Render unavailable estimates and preserve three decimal places."""
    return "—" if x is None else f"{x:.3f}"


def staged_entry_report(root, summary, lines):
    """Publish the separately provisioned diagnostics with their own sample counts."""
    path = root / "raw/staged-entry/summary.json"
    if not path.exists():
        return
    staged = read(path)
    assert staged["sha"] == summary["sha"] and staged["binaries"] == summary["manifest"]["binaries"]
    lines += [
        "",
        "## 错峰入网诊断（独立批次）",
        "",
        "相邻 Node 启动间隔至少 1 秒；规模超过 128 时将 Node 连接上限调到目标规模。"
        "选择正式三轮均无测量窗的工况，各策略各探一轮。预热、测量、派发及健康口径与正式批相同。"
        "混合诊断达标后按策略追加下一档探测。",
        "",
        "|工况|N|负载|策略|测量/健康|观测/s|MB/min|读 P95 ms（Inventory/State）|峰值 RSS MiB|"
        "源变化匹配/应留|Completed/计划|Unknown 含预热|",
        "|---|---:|---|---|---|---:|---:|---|---:|---|---|---|",
    ]
    for r in staged["runs"]:
        audit(root, r)
        measured = "elapsed_s" in r
        cells = [
            r["phase"],
            str(r["n"]),
            r["load"],
            r["policy"],
            ("已测/通过" if r["health"]["passed"] else "已测/未通过") if measured else "入口失败",
            number(r.get("observations_s")),
            number(r.get("mb_min")),
        ]
        if measured:
            cells.extend(
                [
                    f"{r['api']['inventory']['p95']} / {r['api']['state']['p95']}",
                    number(r["rss_mib"]),
                    f"{r['changed_exact_matches']}/{r['changed_source_samples']}"
                    if r["changed_source_samples"]
                    else "—",
                    f"{r['mission_completed']}/{r['offered']}" if r["offered"] else "—",
                    str(len(r["unknown_attempt_ids"])),
                ]
            )
        else:
            cells.extend(["—"] * 5)
        lines.append("|" + "|".join(cells) + "|")
    lines += [
        "",
        "逐轮准入与到达 P50/P95/P99、健康分项、入口失败详情和证据路径均见 "
        "summary.json 的 staged_entry_diagnostic.runs。",
    ]
    summary["staged_entry_diagnostic"] = staged


def main():
    """Join verified receipts to same-phase, same-load, same-policy historical repeats."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    parser.add_argument("--partial", action="store_true")
    args = parser.parse_args()
    root = args.results
    manifest = read(root / "manifest.json")
    status = read(root / "STATUS.json")
    old = defaultdict(list)
    for filename, digest in manifest["baseline_files"].items():
        path = Path(manifest["baseline"]) / filename
        history = read(path)
        assert file_digest(path) == digest and history["sha"] == BASE_SHA
        for r in history["runs"]:
            key = (r["phase"].replace("M1-", "M1+-"), r["n"], r["load"], r["policy"])
            old[key].append(r)
    rows = [read(p) for p in sorted((root / "raw").glob("*/result.json"))]
    groups = defaultdict(list)
    for r in rows:
        audit(root, r)
        groups[r["phase"], r["n"], r["load"], r["policy"]].append(r)
    expected = {
        (phase, n, load, p, rep)
        for phase, cases in [
            ("M1+-A", [(n, "steady") for n in (2, 10, 25, 50, 100, 200)] + [(100, "churn")]),
            ("M1+-B", [(n, "steady") for n in (2, 10, 25, 50, 100)]),
        ]
        for n, load in cases
        for p in POLICIES
        for rep in (1, 2, 3)
    }
    for n, previous in ((150, 100), (200, 150)):
        for p in POLICIES:
            cohort = groups.get(("M1+-B", previous, "steady", p), [])
            if sum(r["health"]["passed"] for r in cohort) == 3:
                expected.update(("M1+-B", n, "steady", p, i) for i in (1, 2, 3))
    actual = {(*k, r["rep"]) for k, rs in groups.items() for r in rs}
    assert len(rows) == len(actual) and actual <= expected
    if not args.partial:
        assert actual == expected, expected - actual
    groups_out = []
    pairs = []
    for k, rs in sorted(groups.items()):
        ph, n, load, p = k
        current = summarize(rs)
        previous = summarize(old[k]) if k in old else None
        delta = {
            m: current[m] - previous[m]
            if previous and current[m] is not None and previous[m] is not None
            else None
            for m in METRICS
        }
        groups_out.append(
            dict(phase=ph, n=n, load=load, policy=p, current=current, history=previous, delta=delta)
        )
        if p == "baseline":
            peer = {r["rep"]: r for r in groups.get((ph, n, load, "slimmed"), [])}
            for r in rs:
                s = peer.get(r["rep"])
                if s and "elapsed_s" in s and "elapsed_s" in r:
                    diff = gap(r["source_reports_s"], s["source_reports_s"])
                    pairs.append(
                        dict(
                            phase=ph,
                            n=n,
                            load=load,
                            rep=r["rep"],
                            gap_pct=diff,
                            comparable=(
                                diff is not None
                                and diff <= 5
                                and s["health"]["passed"]
                                and r["health"]["passed"]
                            ),
                        )
                    )
    cross_version = []
    for key, current_rows in groups.items():
        previous = {r["rep"]: r for r in old.get(key, [])}
        for current in current_rows:
            ref = previous.get(current["rep"])
            if ref and "elapsed_s" in current:
                pct = gap(current["source_reports_s"], ref["source_reports_s"])
                cross_version.append(
                    dict(
                        key=current["key"],
                        historical_key=ref["key"],
                        source_rate_gap_pct=pct,
                        both_healthy=current["health"]["passed"] and ref["health"]["passed"],
                    )
                )
    state = "partial" if args.partial else "complete"
    summary = dict(
        schema="M1+/v1",
        state=state,
        sha=manifest["sha"],
        baseline_sha=BASE_SHA,
        manifest=manifest,
        runs=rows,
        groups=groups_out,
        policy_pairs=pairs,
        cross_version_pairs=cross_version,
        extension_skipped=status["skipped"],
        expected_cells=len(expected),
    )
    lines = [
        "# M1+ 控制面容量实测",
        "",
        f"状态 `{state}`。已取证 {len(rows)} 轮，其中 "
        f"{sum(r['health']['passed'] for r in rows)} 轮通过健康检查。被测主线 `{manifest['sha']}`，"
        f"含 PR #49。历史基线 `{BASE_SHA}`。",
        "",
        "Controller 固定 CPU 0–3，Node 与负载端固定 CPU 4–19、24–39。每策略每工况独立运行三轮，"
        "策略顺序按重复号交替。全员 fresh 后预热 30 秒，随后测量 120 秒。运行级分位数采用最近秩，"
        "连续指标取各轮中位数，计数相加。"
        "CPU 百分比以单核为分母，RSS 取测量末 Controller 的 VmHWM。",
        "",
        f"本次 SQLite v3 WAL 位于 `{manifest['storage']}`。本机 /data 使用机械盘，"
        "历史实机记录为 Samsung 860 DCT SSD。跨版本差值包含介质、共享主机负载与其余主线改动。"
        "DB+WAL 按窗口首尾逻辑文件长度净差计算，每 MB 为 10⁶ 字节，受 checkpoint 相位影响。",
        "",
        "## 遥测与资源",
        "",
        "|工况|N|负载|策略|健康/已跑|进入测量|观测/s|MB/min|CPU %"
        "|峰值 RSS MiB|读 P95 ms（Inventory / State）|变化精确匹配/源变化|",
        "|---|---:|---|---|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for g in groups_out:
        v = g["current"]
        recall = (
            f"{v['changed_exact_matches']}/{v['changed_source_samples']}"
            if v["changed_source_samples"]
            else "—"
        )
        lines.append(
            f"|{g['phase']}|{g['n']}|{g['load']}|{g['policy']}|{v['healthy']}/{v['runs']}|{v['measured']}|"
            + "|".join(
                number(v[m])
                for m in (
                    "obs_write_per_sec",
                    "db_wal_mb_per_min",
                    "cpu_pct_one_core",
                    "peak_rss_mib",
                )
            )
            + f"|{number(v['inventory_p95_ms'])} / {number(v['state_p95_ms'])}|{recall}|"
        )
    lines += [
        "",
        "## 混合派单",
        "",
        "每 5 秒计划一次单角色 Mission，最多两件尚未确认终态。每轮测量计划 24 件。"
        "准入计成功 POST，到达计按 attempt 和 Node 身份关联的首个执行端点回执。"
        "Completed 取排空期内 Mission GET 终态。"
        "Unknown 计截至排空查询的 attempt 与持久化执行恢复事件的去重执行 ID。",
        "",
        "|N|策略|计划/提交/准入/到达/Completed|完成率|准入 P50/P95/P99 ms"
        "|到达 P50/P95/P99 ms|Unknown（测量提交/含预热）|",
        "|---:|---|---|---:|---|---|---|",
    ]
    for g in groups_out:
        if g["phase"] != "M1+-B":
            continue
        v = g["current"]
        counts = "/".join(
            str(v[m]) for m in ("offered", "posted", "admitted", "arrived", "mission_completed")
        )
        quant = [
            " / ".join(number(v[f"{kind}_p{p}_ms"]) for p in (50, 95, 99))
            for kind in ("admission", "arrival")
        ]
        lines.append(
            f"|{g['n']}|{g['policy']}|{counts}|{number(v['completion_rate'])}|"
            + "|".join(quant)
            + f"|{v.get('unknown_attempts_measured', '—')} / "
            + f"{v.get('unknown_attempts_including_warmup', '—')}|"
        )
    lines += [
        "",
        "## 与历史同工况对照",
        "",
        "各列均为本次中位数减历史中位数。"
        "健康不足三轮的行仅描述实际读数。完整两版原值、逐指标绝对差与配对源速率差见 summary.json。"
        "历史混合 N=100 只有独立剖析数据，正式矩阵止于 N=50。",
        "",
        "|工况|N|负载|策略|Δ观测/s|ΔMB/min|ΔRSS MiB"
        "|Δ Inventory / State P95 ms|Δ准入 P95/P99 ms|Δ到达 P95/P99 ms|",
        "|---|---:|---|---|---:|---:|---:|---|---|---|",
    ]
    for g in groups_out:
        if g["history"]:
            d = g["delta"]
            fields = [
                ("obs_write_per_sec",),
                ("db_wal_mb_per_min",),
                ("peak_rss_mib",),
                ("inventory_p95_ms", "state_p95_ms"),
                ("admission_p95_ms", "admission_p99_ms"),
                ("arrival_p95_ms", "arrival_p99_ms"),
            ]
            lines.append(
                f"|{g['phase']}|{g['n']}|{g['load']}|{g['policy']}|"
                + "|".join(" / ".join(number(d[m]) for m in cell) for cell in fields)
                + "|"
            )
    lines += ["", "## 容量边界与证据", ""]
    for p in POLICIES:
        mixed = [g for g in groups_out if g["phase"] == "M1+-B" and g["policy"] == p]
        healthy = [g["n"] for g in mixed if g["current"]["healthy"] == 3]
        failed = [
            g["n"] for g in mixed if g["current"]["runs"] == 3 and g["current"]["healthy"] < 3
        ]
        lines.append(f"- {p} 三轮全健康的混合规模为 {healthy}。有重复未通过的规模为 {failed}。")
    for g in groups_out:
        if g["load"] == "churn":
            v = g["current"]
            recall = (
                f"{v['changed_exact_matches']}/{v['changed_source_samples']}"
                if v["changed_source_samples"]
                else "缺测（正式窗变化样本分母为空）"
            )
            lines.append(f"- {g['policy']} 的 50% churn 语义召回为 {recall}。")
    for k, rs in sorted(groups.items()):
        failures = [r for r in rs if "entry" in r]
        if failures:
            counts = ", ".join(f"r{r['rep']}={r['entry']['max_fresh']}" for r in failures)
            lines.append(
                f"- {k[0]} N={k[1]} {k[2]} {k[3]} 有 {len(failures)}/{len(rs)} 轮"
                f"未达全员 fresh。失败轮次采样中的最高 fresh 节点数为 {counts}。"
            )
    lines.append(
        f"- 两策略输入速率以对称相对差 ≤5% 且双方健康为配对条件。已测配对中 "
        f"{sum(v['comparable'] for v in pairs)}/{len(pairs)} 对满足；各对差值见 JSON。"
    )
    lines += [
        "",
        "raw/ 按轮保存 SQLite 原库、源响应、持久化观测、API 采样、执行回执和进程日志。"
        "仅统计软件回环节点。入口失败的轮次保留失败原因和原始库，对应测量指标为空。",
    ]
    staged_entry_report(root, summary, lines)
    write_json(root / "summary.json", summary)
    tmp = root / "REPORT.md.pending"
    tmp.write_text("\n".join(lines) + "\n")
    tmp.replace(root / "REPORT.md")


if __name__ == "__main__":
    main()
