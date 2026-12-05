# Embodied Memory Loop Scenario v0.1

孤立双机（`dog-a` 四足、`rover-b` 轮式/四足）具身记忆闭环验收场景，覆盖：

1. **T0 无先验基线**：最短路线直达（`east_door`，18m）；
2. **T1 新鲜关闭跨机绕路**：`dog-a` 上报 `east_door=closed`（`Fresh`）后，自动拆解显式绕行航点 `west_corridor_wp -> meeting_room`（42m）；
3. **T2 过期活门两步主动探查**：`east_door=closed` 物理采样年龄超期（`Stale`，防周期轮询洗白）且历史呈开/关波动时，`EmbodiedEpisodicCoordinator` 第 1 跳派 `dog-a` 执行 `passage.inspect@v1(east_door)` 并写回新状态，第 2 跳刷新快照后直走 `east_door`；
4. **T3 多机新鲜冲突核验**：两机同时存在未过期的相反状态报告时，显式标出冲突并触发核验或保守绕行；
5. **T4 长期物体位置召回**：优先前往 `object-sighting` 最近目击区域 `lab_b` 检查目标物体；
6. **T5 历史失败经验规避与审批过期拦截**：根据 `north_ramp` 的 `terrain_slip` 失败记忆避开受限路线/机型，并在 `approve()` 阶段拦截环境翻转的过期草案。

运行入口见 [`../../tools/quality/check_embodied_memory_loop.py`](../../tools/quality/check_embodied_memory_loop.py)。
