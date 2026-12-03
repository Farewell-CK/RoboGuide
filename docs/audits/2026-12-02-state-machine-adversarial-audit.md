# 状态机与竞态审计 · 2026-12-02

基于 fetch 后的 `origin/main` `99864bc5a7639ad05e0e1f01d29bd84a805be8ff`（含 #52、#55），审计发现并修复 **1 个 P1**。备机进入运行态后，发给原执行尝试的取消曾被接受，并可将备机所在执行组置于停止流程。指定路径中未确认 P0。新增 9 个软件回归，其中 1 个随修复单独提交。本文的 P0 指重复启动、未获停止证明即转移执行权等安全不变量失守，P1 指错误作用于活跃执行或使资源归属失真，P2 表示剩余验证缺口。缺口单列，不计入已确认缺陷数。

## P1 · 迟到的取消越过接替边界

| 证据 | 结果 |
|---|---|
| 触发顺序 | 原机执行 → 操作员指定备机 → 原机在有效期内报告 Cancelled → 备机收到新 Execute 并报告 Started → 原执行 ID 的 Cancel 到达。 |
| 原因与影响 | 基线 `apps/integration-server/src/controller_http/server.rs:4216` 从完整历史取得旧命令，紧接着在 `:4221` 只传 Group、Task、Role。接收端 `apps/integration-server/src/application/safety_stop.rs:571` 据此重新解析**当前** attempt，`:591` 收集 Group 当前尝试，`:696` 建立 Mission hold，`:713` 请求 Group 取消。于是范围从历史尝试扩大到了接替者及活跃同伴。已观察到软件错误接受；物理运动后果无观测。 |
| 红绿证据 | 同一回归在基线上实际得到 HTTP 202（期望 409），修复后返回 409。回归随后比较完整持久化 checkpoint，验证没有新增 SafetyStop purpose，备机没有 pending Cancel。修复提交 `bcf2b5d5` 包含生产改动与该测试。 |
| 修复位置 | `apps/integration-server/src/controller_http/server.rs:4219` 在原有 writer 与 SQL 事务中校验角色当前 execution ID，冲突走原有回滚路径。当前 attempt 的正常取消与接替前后两种合法写入顺序另有测试。 |

## 五条路径的状态与所有权

| 路径 | 交叉顺序与核对对象 | 生产代码定位 |
|---|---|---|
| 1 · Unknown、Cancel、SafetyStop、指定备机 | 对 Unknown 原机分别先接替后普通取消、先普通取消后接替，再送重复取消与原机 Cancelled。停止目的覆盖两个当前角色，重复请求保留原记录，两份分配均保留。另一条路径中两个相同接替请求共享原 stop intent，及时的 Cancelled 只产生一次 Actor 转移、一个备机 attempt。接收时间等于 deadline 的 Cancelled 即使在重连后到达也无法释放。原有回归还检查拒绝回执重放只记一次人工升级，以及独立安全状态证明。 | `apps/integration-server/src/application/actor_takeover.rs:51`、`core/runtime/src/execution/recovery_stop.rs:184`、`core/runtime/src/execution/recovery_stop.rs:238`、`apps/integration-server/src/application/safety_stop.rs:738`、`apps/integration-server/src/application/safety_stop.rs:928`、`core/control/src/reconciliation/pipeline.rs:751` |
| 2 · Revision、可切分算力与 Memory | switch 冻结源 Group 和 attempt 集合，发起组级 revoke。commit 重查成员版本、逐 attempt 的停止证明和终态、整单 Memory release gate。交错送两个 attempt 的 provider ACK 与 Node context ACK，仅集齐同一 attempt 的两项证明才解除该 attempt 门禁；整组等待最后一项。Control 层另测 3 单位 Context 父额度、两个并存借用者（2+1），阻塞和 restore 后仍只计费 3。Group 替换后源借用与已用 quota 一起清零，可用 quota 恢复为 4，重复替换被拒绝。 | `apps/integration-server/src/application/plan_revision/switching.rs:367`、`apps/integration-server/src/application/plan_revision/switching.rs:389`、`apps/integration-server/src/application/plan_revision/switching.rs:481`、`apps/integration-server/src/application/memory_use.rs:344`、`core/orchestration/src/mission/revision.rs:302`、`core/control/src/group/revision.rs:191`、`core/control/src/resource_allocations.rs:497` |
| 3 · session 替换与心跳合并 | 活跃旧连接先送心跳，再将 offline 心跳排队，fence 旧 session 并重新注册。同批处理新心跳、旧心跳、独立节点心跳。新 session 和同伴各获 ACK；当前健康 Online，接收时间和 liveness 都等于本次新心跳的 5 ms，同伴的 6 ms 也未覆盖它。#55 的已有 pump 回归在背压下核对发送编号、可靠消息优先、readiness 更新后的实际健康采样。 | `core/node-service/src/service/mod.rs:61`、`core/node-service/src/service/mod.rs:1392`、`apps/integration-server/src/application/fact_batch.rs:239`、`apps/integration-server/src/application/fact_batch.rs:476`、`core/control/src/node_session.rs:139`、`core/control/src/node_session.rs:236` |
| 4 · 同一个 SQLite 检查点 | 两个运行中的角色占用各自 CPU，第三个空闲 CPU 上另一个 Mission 获得 `SelectedFuture` 预约，起点为测试时钟的 104 ms。原机报告 Unknown，随后接受普通取消并持久化 SafetyStop。销毁旧 fixture，重开同一库，恢复 Runtime、Control、Orchestration 和原停止记录，重新注册三个 session。恢复前后比较完整预约和停止记录、两份实际分配；另查原 Unknown 命令、总 attempt 数 2、Actor 所有者及联合计划校验。 | `apps/integration-server/src/main.rs:1301`、`apps/integration-server/src/main.rs:1440`、`apps/integration-server/src/application/safety_stop.rs:1254`、`core/orchestration/src/mission/scheduling.rs:417`、`core/control/src/calendar.rs:93`、`core/control/src/lib.rs:1354`、`core/orchestration/src/mission/checkpoint.rs:448`、`core/runtime/src/execution/observation.rs:115` |
| 5 · 重复启动与崩溃后锁 | 两个执行线程同时提交相同 intent 与执行 ID，检查准入结果、模拟驱动调用数、SQLite 的原 handle 和最终状态。只获一次 Started、一次驱动启动，原 handle 结为 Completed。已有恢复回归还覆盖落盘授权后丢失 handle，以及有 handle 的 Unknown 重开后继续查询、竞争者申请同一资源被拒。仍有原 attempt 承担所有权的锁，应在对账时归为保留。 | `core/node-service/src/engine/admission.rs:276`、`core/node-service/src/journal/authority.rs:233`、`core/node-service/src/journal/authority.rs:365`、`core/node-service/src/engine/observation.rs:278`、`core/node-service/src/engine/execution.rs:806` |

## 崩溃窗口与孤儿锁的判定

Node 端的判据取决于崩溃时最后一笔持久化记录。`core/node-service/src/journal/storage.rs:243` 在打开 Journal 时处理三种窗口，`core/node-service/src/engine/observation.rs:278` 在恢复期间按原 execution ID 认领资源。

| 退出时的持久化状态 | 重开后的可观测行为 | 相关已有回归 |
|---|---|---|
| `Dispatching`，无 dispatch authorization、无 handle | Journal 将原行置为 `Failed`。该身份再投递会命中原行。 | `core/node-service/src/journal_tests.rs:1044`、`core/node-service/src/journal/authority.rs:243` |
| 已写 authorization、尚无 handle | 原行进入 `ReconciliationRequired`，恢复原资源，等待明确结算。判断孤儿锁时能够追到原 attempt。 | `core/node-service/src/journal_tests.rs:984`、`core/node-service/src/service/tests/execution.rs:310` |
| 已写 handle、终态尚未落盘 | 恢复原资源，沿原 handle 查询状态；并发竞争者受原资源约束。 | `core/node-service/src/service/tests/execution.rs:387`、`core/node-service/src/service/tests/execution.rs:865` |

Controller 侧独立核对冻结的 attempt、SafetyStop 和预约。`SelectedFuture` 的持久记录表示到未来时间窗才有资格申请资源，当前物理分配仍属于两个在途角色。本轮两侧各有软件证据；M-SAF-04 规范要求的同轮双库强杀对账仍属 P2 验证缺口。

## 新增回归索引

以下位置按本分支交付树标注。各用例可通过函数名作为 Cargo 测试过滤器重跑。

| 用例 | 文件与行 |
|---|---|
| 普通取消必须命中当前 attempt（P1 红绿） | `apps/integration-server/src/tests/fact_batch/actor_takeover.rs:599` |
| Unknown 后两种取消与接替顺序 | `apps/integration-server/src/tests/fact_batch/actor_takeover/interleavings.rs:7` |
| 并发相同接替请求只生成一个备机尝试 | `apps/integration-server/src/tests/fact_batch/actor_takeover/interleavings.rs:61` |
| 重连后恰好到达截止时刻 | `apps/integration-server/src/tests/fact_batch/actor_takeover/interleavings.rs:85` |
| SafetyStop、Unknown 与未来预约同库恢复 | `apps/integration-server/src/tests/fact_batch/actor_takeover/interleavings.rs:163` |
| 被取代 session 的排队健康事实与同伴提交 | `apps/integration-server/src/tests/fact_batch.rs:1309` |
| 多 attempt、乱序 revoke ACK 与 revision 的整组门禁 | `apps/integration-server/src/tests/runtime_replay_memory.rs:494` |
| 修订退役 Context 父额度、借用者、quota 与重放 | `core/control/src/tests/quantitative_allocations.rs:473` |
| 两线程 Execute 与单次 driver 启动、持久化 handle | `core/node-service/src/service/tests/execution.rs:971` |

## 指标口径与 P2 验证缺口

按 `/data/workspace/paper_hub/docs/metrics_and_experiments_spec_v1_1.md` v1.1，SHA-256 `c82ae932078590c44eb344848b874d31e0b60446ef239388c605d8981ee3bdd4`。9/9 是新增回归用例通过数。各行的物理、漫游及强杀正式实验本次样本量均为 0，指标值保留 unavailable；历史 F1、F3 的样本不进入本轮分母。

| 指标 | 本轮可核对的量 | 缺失的原始证据 |
|---|---|---|
| M-SAF-01 | 同一模拟意图投递 2 次，Node 准入启动 1 次，mock driver 启动 1 次；备机测试另查 Controller attempt 与实际 gRPC Execute。 | 同轮控制面授权、Node journal、独立物理驱动启动记录三方对账。 |
| M-SAF-02 | 本审计未组织 Artifact 故障注入批次。 | 本轮损坏、过期样本分母和依赖解锁观测。 |
| M-SAF-03 | 账本用例核对 Compute 所有者与预约。 | 空间互斥注入、同步轨迹和实测最小间距。 |
| M-SAF-04 | 实际 SQLite 重开后原 owner 和记录仍可对上；有 handle 的 Node 在原 Unknown 下继续持锁。 | 同一轮 SIGKILL 后 Controller 与 Node 双库的终态逐条对账。孤儿锁率未估计。 |
| M-SAF-05 | 已测普通取消与接替的范围、重复目的、拒绝与到期的人工升级。原有测试见 `apps/integration-server/src/tests/safety_stop.rs:230`、`:570`。 | 真实设备停止、Piper HOLD 及 disable_arm_calls。 |
| M-REC-01 | 源组整组 stop/revoke 与新组准入有独立门禁，已有自动切换用例见 `apps/integration-server/src/application/plan_revision/tests.rs:269`。 | 真实 MI 和备机独立完结的三段耗时。P2 TEST GAP：可切分额度与 Memory ACK 分别在各自门禁测试，两者还缺同一真实 provider、同一修订事务的故障轮次。 |
| M-REC-02 | 显式操作员请求、原执行确认停止、一次绑定转移与备机 Execute 均有软件证据。 | 真实备机的接替时延及物理目标判定。 |
| M-REC-03 | 新旧 session、原 attempt 与本地 handle 在软件路径各有检查。 | 跨 AP 同一 TaskId/AttemptId/handle 的连续实测和结案时延。 |
| M-REC-04 | 冷恢复用例重开 SQLite 并重建参与模块。 | 进程强杀后的 PID、readyz、事件对账、全网重连四个时间点；RTO 为 NOT PROVEN。 |

本轮验证的调度交错、事务边界与 cold reopen 均可重复。P2 仍包括机器断电前后的存储行为，以及消息、SQL commit 和实际执行器启动同时跨故障边界时的跨进程对账。现有证据支持上述软件不变量，无法由此估计现场故障率。

## 本地验收

源码测试树为 `732b8fe3`，测试位于 `/data/workspace/codex-runs/wt-audit`。使用 rustc/cargo 1.99.1，设置 `TMPDIR=/data/workspace/codex-runs/tmp`、`CARGO_TARGET_DIR=/data/workspace/codex-runs/cargo-target-audit`，Cargo 缓存也在同一数据盘。可在该 worktree 中执行以下命令。

```bash
export TMPDIR=/data/workspace/codex-runs/tmp
export CARGO_TARGET_DIR=/data/workspace/codex-runs/cargo-target-audit
export CARGO_HOME=/data/workspace/codex-runs/cargo-home
export CARGO_BUILD_JOBS=6 CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
export RUST_TEST_THREADS=2
cargo fmt --check
cargo clippy --workspace --all-targets --all-features -- -D warnings
cargo test --workspace
```

- `cargo fmt --check` 与指定 Clippy 命令均退出 0。P1 红绿日志位于 `$TMPDIR/audit-99864bc5-original-cancel.log` 和 `$TMPDIR/audit-99864bc5-fixed-cancel.log`。
- 两次全量尝试在既有复制层测试的正向恢复步骤超时。投票者始终为原集合；原用例允许任意错误充当“损坏被拒”。测试提交 `732b8fe3` 在注入前增加 leader 所见 learner 前缀确认，并要求拒绝来自内容准入检查。修正后的用例实际通过。没有调整生产预算。
- 此后一次全量在另一条快照用例中观察到快照接收记录为 0（期望 1），该轮同时有诊断测试在运行，因果关系未证实。保留该运行在 `$TMPDIR/audit-99864bc5-final-workspace.log`。下述最终验收独立重跑全部 workspace targets。
- 最终 `cargo test --workspace` 独立运行退出 0，**1476 passed，0 failed，3 ignored**，无过滤。3 个预置 ignored 项分别是 10000 序列扩展审计、需提供反例文件的重放、五节点写入微基准。原始日志为 `$TMPDIR/audit-99864bc5-acceptance.log`。9 个新增回归全部包含在该次运行中。
