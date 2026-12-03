# E1 局部执行器上下文与无进展熔断

## Episode 59 的调用链

感知 RG 臂 109 局共记录 370,095,062 Token，其中局部执行 366,256,606（98.96%）。最高十局占全臂 98.39%，十局官方 PDDL 均为 false。以下定位对应 RG 新跑的 perception-pair-0024，代码 3db88160。该题的另一臂是独立复用的 native EMOS 记录。[逐局审计](/data/workspace/paper_hub/sim_summaries/e1_v1_1_token_and_cost_deep_audit.md)

原始目录为 `/data/workspace/code/roboguide-e1-staged-batch-20261027T015410Z-1ixj2e2l/cases/perception-pair-0024/roboguide`。

- `provider-accounting.jsonl` 的 SHA-256 为 `761a54a5e0099e9c835a400eb33784a4ccc6066c552a7aa928008c1ba485a458`。509 次共 113,546,389 Token，含 2 次初始解释/规划、1 次审查和 506 次局部调用。两名执行器各调用 365 和 141 次，各有 363 和 139 次重选。原始终态记录了 4,000 个仿真步，两端的终止依据均为 `condition-acquisition-budget-exhausted`，官方结果为 false。
- `provider-bodies/call-00509-request.json` 的 SHA-256 为 `7ad46d6ec5a36fe96fed3273cc69a4a702cb6cf989f3a7ae17554497c824a74c`。系统消息绑定 agent_0，所带 1,093 条消息中有 363 条工具回执，前 1,090 条与第 508 次请求逐条相同。最后一次检测为真、到达为假。账本记录输入 526,799 Token、输出 13 Token，审计在该局各请求中均未发现图片标记。
- 在该局的 `vendor-cwd` 内，`habitat-baselines/habitat_baselines/rl/hrl/hl/llm_policy.py:137` 调用 `CrabAgent.chat`，`habitat-mas/habitat_mas/agents/crab_agent.py:115` 再调用本地模型。`habitat-mas/habitat_mas/utils/models.py:27` 默认使用全历史，`:129` 展开每轮交换，`:222` 发送请求，`:233` 追加原始助手调用和工具回执。导航和等待技能可以反复完成，联合感知条件仍然为假。每次重选都重发此前增长的文本，仿真步预算最终终止了该局。上述 EMOS 源码属于归档私有运行副本。

## 基线排查

以下行号取自 `origin/main@99864bc5`。Habitat 文件位于 `integrations/habitat-local-eaios/habitat_local_eaios/`。

| 入口 | 实际约束与缺口 |
| --- | --- |
| 单机、共享 Stage2 | `crabagent_backend.py:168` 委托原始策略，`emos_stage2.py:620` 和 `shared_world.py:939` 限制仿真步。二者共用 `emos_stage2.py:1052` 的反馈实例。`stage2_feedback.py:184` 的上下文开关默认关闭，`:384` 可直接放行全历史。 |
| 独立 live 端点 | `live_world.py:144` 和 `live_bindings.py:227` 只给开启感知获取或搬运导航绑定的部署启用已有窗口。`stage2_context.py:98` 保留完整交换，既有上限为最近 8 轮、131,072 消息字节。该路径已经解决历史长提示，仍可能为同一未达目标反复发短请求。 |
| 重选与引导规划 | `stage2_contract.py:646`、`:865`、`:884` 的两层重选共享同一 0–3 次预算。有效却无进展的动作可绕过该计数。原始 `CrabAgent.init_agent` 在首次规划时直接调用模型，复用传入的历史列表；原策略在零动作后可再次初始化。 |
| Habitat 直接执行 | `backend.py:234` 在有限步数内运行 Oracle，模型调用数为零。native EMOS 臂由外部策略拥有，`native_workload.py:359` 提供工作负载选择与观测入口。 |
| COHERENT | `integrations/coherent-local-eaios/coherent_local_eaios/bridge.py:378` 等待不同作业，每个作业在 `:418` 启动一次有超时的外部 runner。`generic_bridge.py:484` 等待有截止时间，`:844` 和 `graph_bridge.py:626` 执行图动作。这些适配器未构造多轮模型历史，外部容器内部策略由该部署拥有。 |
| Robonix | `integrations/robonix-task/robonix_task/adapter.py:113` 去重并登记，`:143` 按原 deadline 单次派发并消费 Pilot 事件，`:251` 按 handle 读本地持久状态。Pilot 内部模型上下文属于外部服务。失联后的 Unknown 和既有锁继续由原协议处理。 |
| Mission | `mission/src/mission/config.py:221` 限制 Review 修复至多 10 次、预验证恢复至多 2 次，`request_engine.py:1056` 消耗预算；部署恢复在 `:1355` 检查最多 3 次。CLI 在 `cli.py:104` 检查修复次数。`responses.py:1129`、`:1488` 从当前草案、审查意见和绑定输入重建请求。Grounding 在 `grounding_context.py:534` 限 512 KiB，`provenance.py:157` 限启用 trace 的调用与证据。完整 Review/Repair 出站请求未见统一字节或 Token 硬限。独立工作台在 `mission/src/roboguide_workbench/agent_loop.py:318` 限对话字节，在 `:525` 限模型轮数。 |

## 加固行为与 B1 边界

普通受控 Stage2 的单机、共享及独立 live 入口默认复用同一 SDK 消息窗口。系统消息、初始规划、当前观测优先，最近历史只按完整交换保留。强制输入过大则在发请求前失败。原始工具身份、回执和完整历史继续用于既有合同检查和归档。窗口的字节数只度量序列化消息，工具定义、协议开销和供应商分词另计。对于由原模型持有、可能在重新初始化时复用的引导历史，超过 9 轮或 131,072 字节时以 `stage2_bootstrap_history_exhausted` 拒绝重放。首次引导规划使用原始输入。

每个绑定端点有独立计数。部署参数 `--stage2-max-selections` 默认 64 次动作选择，含合同重选；`--stage2-max-stalled-actions` 默认 16 次。连续相同失败动作及结果，或不同动作经过物理步后持续得到相同的负感知条件及分量，都可触发 `stage2_no_progress`。同一次回执只记一次，新证据可打断连续计数。总选择次数封顶时报告 `stage2_selection_budget_exhausted`。两种熔断均先于下一次 Provider 调用和动作派发，证据记录原因、合同、动作序号、计数和阈值。判断使用可观测任务条件，长时间移动且条件未变的任务也可能触发。该预算限定动作选择，初始规划和底层网络传输重试单独计算。

正式 B1 启动器显式选用 `--formal-b1-stage2`，沿用其部署原有的窗口选择和步数预算；带不同数值的额外预算会被拒绝。通用运行在 Local How 中记录新预算。官方 PDDL 判定、配对资格、历史分母和 native 基线保留原口径。

## 验证结果

将第 509 次请求按原 user 交换边界送入实际窗口函数，得到 **1,093 → 28 条消息**，省去 355 个完整交换，保留消息的序列化字节上界为 **54,395**。按原 agent_0 的逐轮回执与条件样本回放计数器，执行 26 次动作选择后，连续第 16 个相同负观测触发熔断。此结果仅度量固定输入和固定动作轨迹；模型看到较短历史后实际会选什么动作、最终 Token 节省和成功率均未实测。

| 隔离回归 | 最终结果 |
| --- | --- |
| Habitat 全部 pytest，含短请求等价、峰值形状裁剪、交替动作熔断、计数重置、零后续派发和正式入口固定策略 | 1,505 passed |
| evaluation 的 B1 / E1 pair 相关 pytest | 689 passed |
| Mission 的 review / repair / requests / recovery / agent loop 相关 pytest | 298 passed |
| Robonix 独立 pytest；COHERENT goal guard 和 recovery boundary | 125 passed，另有 97 个 subtests；3 passed |
| Habitat 全包 Ruff lint / format、strict mypy、函数文档、B1 shell 语法、Habitat Python 3.9 本地 HTTP / SQLite 检查 | 全部通过 |

首次并发 Robonix 测试有两项时限用例超时，独立全量 unittest 和 pytest 重跑均通过。Habitat 长套件在进程软文件描述符上限 1,024 时遇到 EMFILE，调整测试进程软上限为 8,192 后全量通过。本次为软件回归与离线回放，未启动正式实验或付费模型。
