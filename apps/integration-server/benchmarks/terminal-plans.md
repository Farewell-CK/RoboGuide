# 222 条终态 Mission 的计划原文与稳态成本

PR #72 的兼容实现 41dd3630 在本机重新测得 11.98%、12.82%、11.36% 单核 CPU。三轮均有 150 个实际持久事件、72 次保存、33 次 timer/readiness 和零次全量基线写入。每轮批次 p95 的中位数为 81.47 ms，CPU 中位数为 11.98%。本机使用无 SHA-NI 的 Xeon E5-2630 v4、三个 loopback gRPC peer、临时 v3 SQLite、WAL、synchronous=FULL、Incremental，以及全部已完成且已交付、零在途的合成历史。生产目标仍为低于 5%。

## 仅用于 ignored benchmark 的配对实验

对照组已将 executions 和 dispatch_outbox 原文封存 2,532,137 B。在实验组，另将 222 个 Mission 的有序 plan 原文封存为 1,352,203 B。热表示保留完整 Mission 记录及每条 plan 的顺序和包摘要。两臂使用同一 release 二进制，每轮新建 SQLite，按对照/实验、实验/对照、对照/实验交错执行。三轮原始指标随 [CSV](terminal-plans.csv) 保存。PR 独立复测行的空列表示其二进制未采集该指标。

| 222 条历史 | 仅外置两个 Runtime 字段 | 额外外置 MissionPlan |
|---|---:|---:|
| 单核 CPU 三轮 % | 6.86 / 6.86 / 6.65 | 3.97 / 5.10 / 3.88 |
| 批次 p50 / p95 中位数 ms | 32.22 / 50.90 | 20.03 / 35.38 |
| 热 checkpoint B | 1,941,171 | 578,647 |
| 每轮 journal 加链 SHA-256 输入 MB | 260.14 | 61.21 |
| 新连接读加应用恢复中位数 ms | 236.84 | 198.68 |
| 稳态后 RSS 中位数 MiB | 77.1 | 84.2 |
| 全量基线写入 / 72 批 | 0 | 0 |

封存文件和父目录在种子阶段同步。每次恢复先丢弃进程内投影，再从文件验证带序号的每个计划引用，交回原版应用恢复流程。每轮核对完整 wrapper 与当前原文逐字节一致、222 条 Mission/admission/attempt 和空待派发列表。有效 JSON 中修改一个计划字节、删除计划包、损坏或删除 Runtime 包均触发拒绝。首次 smoke 使用整段 Orchestration 匹配，调度字段变化使其回退到完整 plan，冷恢复断言发现了问题。修正后的夹具对每条原始 plan 和生命周期复核，保留其他字段的实际字节。表格仅统计修正后的测量。混合活跃任务、Unknown、取消、迁移、断电、备份/副本及旧 reader 代际隔离仍需单独设计和验证。此原型仅在 Linux 测试模块中运行。

在本分支使用独立 Cargo target。两臂均设置 RG_BENCH_TERMINAL_PAIR=1 和 RG_BENCH_HISTORY=222，实验组另设置 RG_BENCH_MISSION_PLANS=1。运行 cargo test --release --locked --offline -p integration-server --features bench-checkpoint-bytes --bin integration-server steady_history_writer -- --ignored --nocapture --test-threads=1。计时排除构造历史和冷恢复。原始配对二进制 SHA-256 为 27aff5f0e7cddfd6e6cfb1ee0c2bbe9806441179302581b68315a28a216d76d7。

## 现有格式的耗时参照

固定同一逻辑核，连续摘要 100 份 4,500,541 B 的数据，每份修改一个字节，各后端的最终 SHA-256 一致。三轮进程 CPU 中位数为 ring 2.09 s、系统 OpenSSL 1.73 s、工作区 sha2 3.69 s。按既有 222 条历史每 33.55 s 测得的约 634 MB journal 加链输入折算，ring 对应约 8.8% 单核，OpenSSL 对应约 7.3%。这是本机独立 SHA 微基准的估算，实际 Controller 延迟见上表。

另测相同 4.5 MB 缓冲中首个差异约在第 350 KB、后继长后缀不变时的双向精确字节扫描。800 次扫描的三轮耗时中位数从 356.39 ms（64 B 比较）降至 254.86 ms（先比较 8 KiB）。该差额在每秒 2.15 次保存下仅相当于每秒约 0.27 ms，生产代码沿用原实现。
