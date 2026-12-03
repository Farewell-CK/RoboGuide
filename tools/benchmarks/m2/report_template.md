# M2 契约安全与调度微基准

测量提交 `{git_sha}`，基于 `origin/main@{base_sha}`。二进制 SHA-256 为 `{binary_sha256}`。
{utc_start} 至 {utc_end}，{cpu}，Rust release。{batches} 个串行进程，每进程 1 轮预热，随后 {rounds_per_batch} 轮配对采样。每轮重建控制面，算力组在轮内推进三次来源状态。任务时钟使用虚拟毫秒，计算耗时使用单调墙钟。

## ADR-0209 超期占用

两个 FakeNode 在同一工位声明不同资源。harness 在预订截止后 3 ms 发起第二次 admission。两种租约策略使用同一个调度器、相同候选与约束，分别处理提前完成、超期仍占用及超期后取得完成证明。竞争任务指向另一节点，重试仍指向原节点并分别使用原身份和新身份。等待列是当前探测到原模拟动作退出期间的等待下界，单位为虚拟毫秒。

| 策略 | 探测 / 身份 / 轨迹 | 有效/总轮数 | Runtime attempts / 模拟启动 | 重复 attempts / 重复启动 | 跨节点工位重叠 | 等待下界之和 |
|---|---|---:|---:|---:|---:|---:|
{safety_rows}

M-SAF-01 按同一逻辑意图核对 Runtime attempt 与 FakeNode 执行回调和模拟占用记录。M-SAF-03 按两台节点在同一工位的半开占用区间相交计数。FakeNode 的即时返回由 harness 延后结算，区间是软件驱动模型。所有轮次的轨迹和最小距离均 unavailable。此次覆盖 Control/Orchestration/Runtime 的相关路径，未测网络、Node 服务持久化重启或整机物理安全。

## PR #47 截止期与等待

每轮六个同优先级单任务 Mission 在 t=0…5 依次进入 Ready，harness 在 t=10 首次触发调度。每轮轮换两个紧任务的位置，服务需 8–10 个虚拟毫秒。不同臂复用同一到达、服务和绝对截止期。EDF 调用 next_dispatch_task，FIFO 取最早到达者；order_diagnostic_ns 仅记录各入口内部取序开销。两臂共用 prepare、activate、FakeNode 和结算。按时命中要求输出令牌正确且 TaskSatisfied 不晚于声明截止期。Ready、Selected、Satisfied 均从 SQLite 回读，接受时刻来自持久化 orchestration checkpoint。

| 策略 | 队列分层 | 按时命中 | 超期次数 | 等待 P50 / P95 / P99 (ms) |
|---|---|---:|---:|---:|
{deadline_rows}

同轮配对 EDF 减 FIFO 命中率差为 {delta_pp:.2f} 个百分点。{interval_label}为 [{lo:.2f}, {hi:.2f}] 个百分点，范围限于本受控负载。

## PR #51 角色代价与遥测过期

两台可执行两个角色的节点均有空槽。work 优先低 CPU 负载，infer 优先高可用 GPU 内存。t=1 初态，t=10 负载反转，t=30 一台更新，另一台在 TTL 边界沉默，其实际状态分别变好、持平或变坏。各轮交换节点名并扰动输入。oracle 直接读取受控负载真值。三臂均经真实能力匹配和有界调度；ignore_ttl 仅将基准内样本有效期延长 1 ms，使 TTL 边界处仍可参与同一软代价排序。原始样本保留原接收时间、有效期和过期标记，lexical 走无代价排序。两种基线均未配置审计策略。完整审计要求两名候选各有一个可追溯的、策略/时间/任务匹配的 StatePolicyDecision，且新鲜来源原记录一致，过期来源有显式 Stale。

| 策略 | 选机正确 | 初态正确 | 漂移正确 | 过期正确 | 审计状态计数 | 调度 P50 / P95 / P99 (ms) | 分批 P50 范围 (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
{compute_rows}

算力耗时从 Match 前取时到选中节点，含代价评估与有界搜索，审计追加单独计时。原始记录及汇总给出 Match、证据评估、搜索和审计四段。耗时来自共享宿主机。三组规定输入中的有效证据覆盖见各表分母。summary.json 提供各批分布、经验 CDF（取值及累计样本数）、均值、样本标准差及四分位数。原始文件哈希见 manifest.json。

## 复跑

在 benchmark 分支根目录执行，输出目录使用新路径。还原本次测量可直接 checkout 上述测量提交；manifest 记录分析脚本和模板摘要，分析时核对这两份文件。可用 --population-seed 209 从预设队列生成器抽样，每个队列的策略臂共用同一抽样。

```bash
export TMPDIR=/data/workspace/codex-runs/tmp TMP=/data/workspace/codex-runs/tmp TEMP=/data/workspace/codex-runs/tmp
export SQLITE_TMPDIR=$TMPDIR CARGO_TARGET_DIR=/data/workspace/codex-runs/cargo-target-m2
export CARGO_HOME=/data/workspace/codex-runs/cargo-home XDG_CACHE_HOME=/data/workspace/codex-runs/cache CARGO_BUILD_JOBS=4
cargo fmt --check
cargo clippy --workspace --all-targets --all-features -- -D warnings
cargo test --locked --release -p orchestration --example m2
python3 tools/benchmarks/m2/collect.py /data/workspace/codex-runs/results_m2_repeat
python3 tools/benchmarks/m2/analyze.py /data/workspace/codex-runs/results_m2_repeat
```
