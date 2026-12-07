# 三节点 Controller 稳态性能

在 Xeon E5-2630 v4 上，PR #69 的父版本和本分支分别使用 16.60%–18.62% 和 14.16%–16.09% 的单核 CPU。两轮均消除了稀疏更新下的周期性全量基线写入。当前实现未达到 5% CPU 验收线。全部运行使用本机临时 SQLite 和 loopback 节点。

## 可复现负载

Linux、rustc 1.99.1、release 优化、v3 standalone、Incremental、WAL 和 synchronous=FULL。每次从空库构造 222 个 Completed Mission，各有一个已完成的 Runtime attempt、一个 admission receipt 和原始事件。合成工作参数每份 5,250 B。初始 ServerCheckpoint 为 4,500,541 B。3 个已注册 peer 按 465 ms 的批次通过真实 gRPC 交付健康心跳与两个独立 State channel 的 observation。每轮有 150 个输入、150 个新增持久事件、72 个新增 command/save、33 次 timer 和 readiness，约 4.47 events/s、2.15 saves/s。测试断言实际事件和保存数，逐一等待 ACK。

```sh
cargo test --release --offline -p integration-server --bin integration-server steady_history_writer -- --ignored --nocapture --test-threads=1
```

Before 的运行时基于 f2f63a4d。在独立 checkout 应用 b1abd38b 的测试夹具，使用 c7f32186 的 steady_bench.rs，把夹具内 admission 的 Arc::make_mut 改回父版本的 map.insert，并将 timer_writer_enabled 的实现设为父版本每秒实际执行的 log.write_status().is_ok_and(|s| s.write_enabled)。After 使用 c7f32186。按 Before、After、After、Before 顺序单独运行已构建的测试二进制，轮内计时排除构造历史。进程 CPU 取 Linux user+system ticks 除以经过时间，包含进程内 loopback peer。批次延迟计生产 fact driver 从接收已收集的批次到返回。测试的 timer 和 readiness 依次执行，生产中的任务可独立调度。本机内核限制 perf_event，阶段数据来自应用诊断点。两个版本各两轮，未连接 ThinkPad，未测生产 SLO。

| 指标 | Before 两轮 | After 两轮 |
|---|---:|---:|
| 进程 CPU，单核 % | 16.60 / 18.62 | 16.09 / 14.16 |
| 单批 p50，ms | 68.26 / 80.72 | 79.34 / 71.22 |
| 单批 p95，ms | 90.58 / 95.94 | 95.22 / 86.24 |
| 单批最大，ms | 139.96 / 140.56 | 145.49 / 108.57 |
| timer 加 readiness p50，ms | 28.25 / 28.97 | 5.46 / 5.61 |
| 全量基线写入 / 72 批 | 2 / 2 | 0 / 0 |
| 平均堆分配 B/批，另测 | 18,011,242 | 2,386,677 |

每轮约 33.55 秒。CPU 两轮算术均值从 17.61% 到 15.13%。批次 p50/p95 区间重叠。用 glibc libmemusage.so 单独运行相同 release 测试二进制，分别设置 RG_BENCH_BATCHES=1 和 72，以两次进程的 heap total 差除以 71，估计额外批次及相应 timer、SQLite、传输的分配量。原始总字节分别为 Before 2,400,239,075 / 3,679,037,227，After 2,371,323,734 / 2,540,777,774。这个指标包含所有线程，RSS 需独立测量。

早期校准夹具包含纯心跳批次，72 批只产生 49 次保存；早期阶段计时也未包含生产 timer 的写状态查询。上表仅使用最终负载。

## 已测热点和存储约束

- Save 阶段第二轮合计从 4.264 s 到 3.852 s，单批均值从 59.23 ms 到 53.51 ms。Clone 阶段两类 fact 合计从 33.47 ms 到 7.37 ms。计时包含调度和 I/O 等待。
- 已编码 String 移交给事务缓存。上一份快照失去所有引用后才取回空 buffer；未变化的 timer 可立即归还 buffer。每个 store 最多保留一个空 buffer。Group 和 admission 索引通过 Arc 写时复制，失败候选可独立丢弃。
- 到 32 条 delta 时，已验证的同 schema、无 trigger、已记账的 standalone 事务可沿用原基线行。基线保持原始字节和事件序号，在新存储 revision 重新计算摘要，随后写入到当前真实快照的一条 Copy/Literal delta。旧链删除、head 替换和原始 command 一起提交。新链有两个连续存储 revision，一次正常 command revision。冷缓存无基线引用、schema 改变或 delta 不合算时仍可写全量。保留原基线的内存代价可达一份 checkpoint，实际可恢复链始终至多 32 条。
- 主库和 TEMP trigger、连接写计数、外部提交、DDL、savepoint rollback 和重复 command 均参与验证边界。完整探测后的常规同 schema 压缩可延续 witness，要求原 checkpoint 和 journal 写入的行数与连接计数一致。
- 用 **f2f63a4d 的实际二进制** 对在线 SQLite backup 制作的两个离线副本运行 --inspect-checkpoint。32 条 delta 时 base/head=7/39，换链后为 40/41，分别恢复 event_sequence 4499 和 4500，两个输出均为 4,501,416 B，原始 UTF-8 字节的 SHA-256 均与各自的 journal head 完全一致。此专项使用同规模的早期校准夹具。
- timer 的调度检查直接读取写禁用锁存状态。metrics 路径的 latest_sequence 仍查询原始 SQL 事件最大序号；已验证连接可复用 checkpoint 高水位。一个独立 debug 微基准在 4.5 MB、32 条 delta 时连续查询五次，父版本累计 3,388 ms，优化后小于 1 ms。遇外部变化后重新读取和检验链。只含事件的数据库仍可查询序号。
- 本机无 SHA-NI。使用本次编译所用的 ring，对 4,499,809 B 计算原始字节与长度分隔链域的两份 SHA-256。160 对摘要耗费 6.34 CPU 秒，折合每次 39.6 ms、2.15 次/s 时约 8.5% 单核。将同一输入按 16 KiB 或 64 KiB 交替送入两份 context，耗时分别为 6.78 和 6.77 CPU 秒。此结果限定于当前软件实现和机器。保留两个独立摘要。分段 Copy 可省装配，但此轮仍物化连续字符串，未更换滚动指纹索引或实现分段存储。

## 兼容性与交付

cargo fmt --all -- --check 及指定五包 all-targets Clippy -D warnings 通过。control 206、runtime 46、orchestration 85、state 234、integration-server 392，共 963 项通过，0 失败，默认运行 6 项 ignored。稳态 ignored test 独立执行。新增检查覆盖原始 owned buffer 移交、事务回滚与复用、候选 Group/admission 隔离、两次换链、主库与 TEMP trigger 下的完整压缩、外部篡改、事件查询与 timer 禁用边界。建议以 #69 为 base 单独审阅本分支。

## 后续设计建议

这份夹具中，序列化前的 Runtime 为 2,647,994 B，其中 executions 约 1.26 MB、dispatch_outbox 约 1.27 MB。Orchestration 为 1,423,367 B，Control 为 260,713 B。三者分别相当于外层总字节的 58.8%、31.6%、5.8%，外层转义和其他字段占其余部分。这些比例取决于合成计划参数及 outbox 留存方式。

未来可单独设计带 generation fence 的冷历史格式，先按真实终态类型核对 attempt、outbox 和原命令之间重复的不可变字节。保留原始 payload、原时间、来源、command receipt、长度和摘要。仅在终态、outbox 交付、无未决 stop/Unknown 及备份/副本引用覆盖均有证明时，允许热 checkpoint 引用已完成归档。归档内容与引用需可原子恢复，丢失或篡改时拒绝启动。先做旧库无损导入、断电恢复、重放和版本拒绝测试，再量化热 checkpoint 规模和 CPU。

## 12 月 8 日追加测量

在同一台本机用上述命令交错运行 b496c950 和 e3cb5774，各三轮。每轮断言通过，150 个新增事件、72 次保存、33 个 timer，每轮约 33.55 s。

| 指标 | b496c950 三轮 | e3cb5774 三轮 |
|---|---:|---:|
| 单核 CPU % | 15.32 / 12.82 / 13.50 | 13.64 / 13.54 / 13.64 |
| 单批 p50，ms | 77.53 / 56.86 / 60.52 | 72.75 / 67.51 / 70.94 |
| 单批 p95，ms | 99.06 / 85.01 / 87.52 | 90.04 / 87.90 / 88.72 |
| timer 加 readiness p50，ms | 5.43 / 5.36 / 5.01 | 3.50 / 3.52 / 3.28 |
| 全量基线写入 / 72 批 | 0 / 0 / 0 | 0 / 0 / 0 |
| 堆分配估计 B/批 | 2,386,811 | 1,002,201 |

CPU 的三轮均值分别为 13.88% 和 13.61%，波动范围重叠。单批 p50 的三轮均值从 64.97 ms 升至 70.40 ms。较稳定的收益是 timer 耗时和堆分配。用上文相同的 libmemusage 差分方法，1/72 批的 heap total 分别是 2,371,323,651 / 2,540,787,253 B 和 2,371,323,998 / 2,442,480,288 B。

- timer 每轮调用两次 hazard monitor。当系统既无 decision policy registry，也无保留的 hazard watch 时，现在可省去这两次完整 attempt history 的复制。已有 watch 继续执行其原监控和撤销检查。
- 在基线的独立 40 批诊断运行中，journal SHA-256、链 SHA-256、delta 编码三个阶段的墙钟中位数分别是 35.91、24.92、0.80 ms。相邻快照公共前缀的中位长度是 350,089 B。journal 现在逐字节比较完整的 64 KiB 前缀块，使用属于上一个不可变快照的 SHA-256 中间状态继续计算。元数据不同的链摘要仍按完整输入计算。
- 同机单核固定亲和性微测，每次 4,500,541 B，在第 350,002 个字节制造差异。每轮 96 次，三轮中位数从 19.06 ms 降到 17.42 ms，每次与完整 SHA-256 核对。该微测的改善局限于 journal 摘要阶段。
- 新增回归验证前缀增长、缩短、UTF-8、短输入、事务回滚和冷启动，并验证运行中的任务从无策略切换到有策略时仍会按原始 deadline 触发停止。本轮 fmt、指定五包 all-targets Clippy 和两组测试均通过，964 项通过，6 项默认 ignored。CPU 低于 5% 的目标仍待达成。
