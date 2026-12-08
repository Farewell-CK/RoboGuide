# Controller 成本随终态历史增长的测量

本机 Xeon E5-2630 v4，Linux release，三个 loopback gRPC peer，独立临时 v3 SQLite，Incremental、WAL 和 synchronous=FULL。每次从空库构造历史，所有 Mission 均为 Completed，每条有一个 attempt 和一份 admission，稳态在途数固定为零。每轮均断言 150 个持久事件、72 次保存、33 次 timer/readiness 并等待 ACK。总时长 33.49–33.73 秒，约 4.45–4.48 events/s、2.13–2.15 saves/s。负载参数和原始版本对照见 [稳态夹具](steady-controller.md)。

## 原有格式

在 a164ca79 上增加测量。下表取每个历史规模三轮的中位数。CPU 为进程的 user+system 时间占一个逻辑核的比例，包括同进程内的 peer。p50、p95 取每轮 72 个 fact 批次的近秩分位数。SHA 统计从进入 journal 和链摘要的 SHA-256 实现处累加实际字节，含域头和基线重绑定，排除准备和测量后的恢复。MB 用十进制。

| 终态数 | 最终 checkpoint B | CPU % | 单批 p50/p95 ms | journal/链 MB 每轮 | 全量写/72 批 | RSS MiB | 新连接读取并恢复 ms |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 10,825 | 0.96 | 10.03 / 12.65 | 0.78 / 0.78 | 8 | 27.7 | 2.26 |
| 50 | 1,022,705 | 3.97 | 21.89 / 37.69 | 68.98 / 75.68 | 0 | 41.5 | 80.99 |
| 222 | 4,503,765 | 12.99 | 61.31 / 89.36 | 301.00 / 333.28 | 0 | 73.9 | 318.00 |
| 1000 | 20,249,696 | 52.19 | 236.61 / 271.02 | 1,350.95 / 1,490.38 | 0 | 297.4 | 2,659.09 |

SQLite 重建使用新的只读连接，计时延伸至正常应用 wrapper 恢复完成。每轮验证恢复后的 Mission、admission 和 attempt 数量。保留 OS 页缓存与进程内已打开的事件服务。每组仅三次恢复，最大观测值依次为 2.36、88.37、360.45、2,773.71 ms。RSS 包含准备历史时分配器保留的内存。零历史组全量写的是约 10 KB 的小快照。1000 条组的准备耗时跨越真实 gRPC 租约，因此每构造 32 条历史便通过原协议为三个 peer 发送心跳并等待 ACK，另三组沿用原有准备流程。所有准备事件均在计数窗口之外，1000 条组冷读的起始链位置会受准备事务影响。

## 只外置两个 Runtime 字段的独立实验

实验分支 experiment/controller-terminal-fields-20261208 仅在 Linux 测试二进制、显式启用的 ignored benchmark 中改变表示。夹具将 executions 和 dispatch_outbox 的两个原始 JSON 值作为 2,532,137 B 的私有文件写入并同步，将它们在热快照中的原位置绑定到文件的 SHA-256。还有一份 1,423,367 B 的原始 Orchestration JSON。比较两臂时使用同一个隔离构建的测试二进制。三轮依次按 full/sealed、sealed/full、full/sealed 运行。

| 三轮中位数 | 完整表示 | 两字段外置 |
|---|---:|---:|
| CPU % | 14.96 | 8.18 |
| 单批 p50/p95 ms | 74.95 / 94.61 | 37.59 / 56.17 |
| 热 checkpoint B | 4,503,753 | 1,941,165 |
| journal 加链的 SHA-256 MB / 72 批 | 634.28 | 260.14 |
| 每 72 批全量写 | 0 | 0 |
| 只读重建 / 读加恢复 ms | 229.28 / 340.16 | 95.37 / 253.45 |
| 进程 RSS MiB | 73.6 | 77.0 |
| 堆分配估计 B/额外批 | 1,445,487 | 1,181,525 |

每组 CPU 原始样本依次为 15.43%、14.96%、13.83% 和 8.18%、8.68%、7.58%。两组单独的三轮对照应各自比较。主机同时承担其他工作，本机没有 SHA-NI。4.5 MB 完整快照仍按生产序列化路径装配，原型匹配整段原始 Runtime 再缩短缓冲，因此保留了原始装配时间与额外的常驻内存。原型每次恢复均丢弃进程内投影缓存，从磁盘校验后恢复与原始 Controller 逐字节相同的 wrapper，恢复后的待派发列表为空。缺包和坏包均返回错误。

堆分配用 glibc libmemusage 对相同二进制独立测 1 批和 72 批，将进程总分配差除以 71。两组总量分别为 2,457,870,669 / 2,560,500,245 B 和 2,477,256,421 / 2,561,144,697 B，包括恢复和测试验证的差额。常规 CPU 样本关闭分配探针。

## 复现与下一项实验

每个工作树用独立 CARGO_TARGET_DIR。在基准分支运行以下命令，依次将 RG_BENCH_HISTORY 设为 0、50、222 和 1000，每次一个全新进程。原型分支的 222 条对照分别取消设置和设置 RG_BENCH_TERMINAL_PAIR=1。三轮全部原始指标在 [history-scale.csv](history-scale.csv)。

```sh
export CARGO_TARGET_DIR="$(mktemp -d)"
RG_BENCH_HISTORY=222 RG_BENCH_BATCHES=72 cargo test --release --locked --offline \
  -p integration-server --features bench-checkpoint-bytes --bin integration-server \
  steady_history_writer -- --ignored --nocapture --test-threads=1
```

1000 条组原始准备因会话过期而拒绝执行上报，修复后从空库独立重跑三次。早期原型曾因共享 Cargo target 选择了对照二进制，这些样本全部排除。最终两字段对照要求包大小、热快照大小、进程退出码和恢复断言同时满足。最终两臂的可执行文件 SHA-256 均为 e1d3f128d9c585a7e502676ed6c4fe2a55a7ab82fb85a4cba58994dac3a166df。

在保持旧库和全部命令证据的产品设计中，最先应测独立的终态 MissionPlan/Orchestration 原始字节引用，用完整存储代际绑定私有不可变包，再检查活跃、Unknown、跨 Mission 引用和取消等混合负载。当前实验只测全部已交付且已完成的合成历史。迁移、备份/副本覆盖、断电恢复、旧 writer 拒绝和真实 ThinkPad SLO 均待独立验证。8.18% 仍高于 5% 目标。
