# Memory V1 运行与验收

本版面向有明确场地、通道和载荷绑定的单次配送。记忆只影响规划候选。局部导航、停障、定位和动作许可仍由各自的执行与安全系统负责。未配置的普通服务保留原流程。见 [ADR-0266](../decisions/0266-memory-v1-admission-and-service-lifecycle.md)。

## 一条命令复测

在仓库根目录准备对应版本的 integration-server 和 roboguide-node，默认从 target/debug 读取。运行前确保 uv 能取得锁定的 Python 依赖、独立适配器依赖和 MuJoCo 3.3.7。无须模型密钥或现场设备。

```bash
uv run --frozen python tools/quality/check_memory_v1.py
```

可传入 `--controller-bin` 和 `--node-bin` 指定可执行程序。默认分配新临时目录并打印路径，传入 `--output-dir` 时拒绝非空目录和符号链接。每步保留单独日志。中途失败查看 progress.json 和对应日志，保留现场，用新目录重跑。只有全部通过才写顶层 gate-result.json，记录 Git 提交、程序摘要及各场景结果文件摘要。

| 验收范围 | 关键检查 |
| --- | --- |
| Mission 离线 | 14 个固定模型回复样例，其中 8 个必须阻塞、6 个允许进入待执行。另测关闭审查、延迟执行、独立审批、租户和刷新故障 |
| Robonix | 真实回环 gRPC 传输模拟 Pilot 事件，验证原任务归属、结构化拒止、错误来源、重启与写入失败 |
| 具身记忆 | 原 T0 到 T5 六场景，保留原始分母 |
| 仓库 | 一次故意拒止和三次送达。另有三次载荷对照只生成草案 |
| 医院 | 一次未派车的检索对照、两次故意拒止和三次送达。复核与过期使用模拟时钟 |
| Mission HTTP | A 拒止、B 绕行、解禁后重启 B 并恢复原草案。重放相同 HTTP 命令不能增加 Execute。撤销提供者后旧草案不得启动 |

故障注入测量的是错误提案能否通过独立规则，不能推算真实模型的错误率。各场景的送达数、预设拒止数与未派发数分别报告。运行部署验收前，需要单独核对实际车辆及现场传感器条件。

## 启用单通道配送

复制部署配置，在 `[service]` 内替换同名项。以下示例针对医院场景给定的载货班次，示例摘要对应仓库内的 hospital.xml。部署时用实际世界文件的 SHA-256，路由参数必须与现场执行器的通道标识一致。不能从任务自然语言、车辆别名或历史载荷推断本次载荷。载荷未知时删除 cargo_loaded。不同部署范围使用独立的服务与请求存储。

```toml
grounding_world_payload_schemas = ["roboguide.world.passage-state/v0.1"]
grounding_memory_content_schemas = ["roboguide.memory.failure-episode/v0.2"]
grounding_admitted_memory_providers = ["embodied-conditional-failures"]
grounding_scene_topology_path = "scenarios/hospital-supply-loop-v0.1/scene-topology.json"
grounding_expected_world_digest = "sha256:942e6ace5b7e953c9daa1eff1b58fb7c9b550cafe5acca0323bad6a98944ed71"
grounding_failure_index_enabled = true
grounding_failure_refresh = { tenant = "local", interval_seconds = 30, batch_size = 32 }
grounding_passage_scope = { operation_contract = "object.relocate@v1", robot_kind = "wheeled", cargo_loaded = true, origin = "stores", destination = "ward" }
verify_grounding_freshness_on_approval = true
```

任务服务需同时绑定对应的能力目录、角色资源和请求契约。医院门禁使用场景目录、按班次分配的计算资源和确定性规划器。使用 Responses 规划时，原有 `mission.llm.enable_memory_briefing` 可控制简报投影。是否展示简报不改变规则校验。只有声明为单通道配送的专用服务适用此配置。通用或多任务服务不要套用该范围。

回环服务使用 local。远程部署需要现有 mTLS 身份和明确授权的 Artifact 租户。刷新只使用指定租户，禁止通配符。不要设置 grounding_memory_query_limit，满页不能证明目录完整。刷新周期为 1 至 86400 秒，每批最多 64 份正文。值为 32 时，100 份新正文通常分四批核验。首次建索引、重启重建、增量同步和前台检索分别计时。原始目录仍需每次读取，命中的代表正文仍需重新核验。缓存上限为 2048 个清单身份，超出时检查重复淘汰和覆盖缺口。

可用 `grounding_failure_deadlines` 指定每个原始摘要的 review_at_ms 与 expires_at_ms，采用 Mission 管理时钟。没有策略时不推断过期。过期不能代替解禁。解除限制需要当前无冲突的 Fresh 开放观测、原始摘要和匹配的解除原因。聚合记录中的其他摘要继续独立生效。

## 执行回执接入

在受信任的本地执行器中使用 `robonix_task.delivery.DeliverySettlement`，把已有执行函数交给 `wrap`。场景门禁中的例子见 [配送工作流](../../tools/quality/check_crate_experience_loop.py)。调用方保留执行幂等责任，包装器只调用一次已有执行函数并处理终态。稽核原始 attempt_id、mission_id、task_id、操作和通道。只有 FAILED 和结构化 refusal_receipt 可以触发提炼。拒止需要实际停稳测量，至少 4 秒，位移不超过 0.01 米且速度不超过 0.01 米/秒。

使用原生 Pilot 事件时，由部署通过 Adapter 的 failure_reporter 绑定 NativeFailureReporter，固定本地工具提供者、契约、场景及已有操作权限。仅归属于原任务的失败叶节点可提供结果。leaf_result.output 是 JSON 对象，schema 为 `roboguide.local.delivery-refusal/v0.1`，含 session_id、plan_id、call_id 以及 refusal_receipt。原请求必须已有通道绑定。仅有 task.delegate 文本的旧部署不具备这些证据。缺少受信任数据时不创建经验，也不重发 Pilot 任务。

独立交付执行器也可向本机受保护目录原子提交不可变的终态文件。Connector 保持原有的 Node 发现和导出路径。除原有启动项外，显式给出 `--embodied-memory-root`、`--node-id`、`--delivery-terminals`、`--delivery-scene`、`--delivery-world-digest`、`--delivery-robot-kind` 与 `--delivery-region`。Node 仍需配置对应的 Memory Provider。只允许受信任的本地执行器写入此目录，摘要用于校验字节一致性，不提供写入者认证。

文件对象含四项。schema 为 `roboguide.local.delivery-terminal/v0.1`，binding 为 DeliveryBinding.identity 返回的部署标识，request 为原请求，terminal 为已提交的失败结果。使用 robonix_task.journal.canonical 的 UTF-8 字节，文件名为原始字节的小写 SHA-256 十六进制加 .json。单文件上限 128 KiB。先写入同一文件系统下的临时文件，刷盘后以不可覆盖方式发布最终名称并同步父目录。保留原始日志。不要在目录中放置符号链接、其他 JSON 或未经核验的模型输出。

## 排障与恢复

| 观测 | 处理 |
| --- | --- |
| /healthz 正常，/readyz 返回 503 | 查看 failure_index。warming 表示正在预热，unavailable 表示上次采集失败。检查端点、租户、目录完整性、拓扑与正文 |
| /metrics 中的 failure_index | 查看 batches、body_requests、errors 和 pending。指标只统计后台刷新，不能当作前台请求耗时 |
| passage_index_unavailable 或 passage_evidence_incomplete | 保留 Blocked 回执，确认覆盖与授权恢复，再显式 retry。新草案需要重新授权 |
| failure_active、closed_or_conflicting | 选择已获准的其他路线，或取得新的观测。通道恢复不能清除未引用的其他失败 |
| failure_needs_review、failure_expired、passage_conditions_unknown | 核对真实载荷和现场证据。不能把未知载荷当作空载 |
| passage_evidence_changed | 旧草案所依据的授权、清单、组或解除证据发生改变。重新生成草案 |
| capacity_exhausted、rejected 或 Connector 拒绝发现 | 保留原始执行终态，检查空间、权限、来源和回执冲突。不得自动删除历史或重发执行命令 |

停用时先停止接收该专用范围的新请求，保留未决执行与旧回执，按原有恢复规则处理。关闭服务会等待刷新线程，重启从重新获准的清单重建索引。不要通过关闭保护重放旧草案。
