# 手机后摄回放工具

使用项目的 Android SDK、JDK 和 Python 3.10 以上环境。Python 需要 NumPy 和 Pillow，几何诊断还需要 OpenCV。运行目录为 RoboGuide。请把本地录制保存在私有目录，避免将原始相片和位置轨迹提交到代码仓库。

## 录制核验

```sh
python3 tools/phone_replay/replay.py "$ARCHIVE" "$OUT" --geometry
```

输入单次解压后的完整手机后摄导航记录目录，包含 events 文件与 artifacts 子目录。建议使用新的输出目录。输出 summary.json、trace.json、frames 以及可选的 multiview.json。按推理编号关联，并核对采集时间、相机帧号、参与建图的图像文件校验值和位姿时间。缺少配对文件会报错。当前只覆盖后摄的 448×336 彩图与 384×288 语义。旧版和已修正的投影原点由归档元数据区分。代价重建与录制不一致时退出，保留不一致格子数。

trace.json 给出每张代价图的起点、膨胀前代价、7×7 最大值来源、Sobel 边缘、语义中值和邻近体素。nearby_votes 记录标签、三维坐标及最近一次落入同一 20 厘米体素且类别相同的候选像素。最后一个字段为相机帧号、横纵像素、估计深度、同类像素数和位姿代次。历史候选可能有多个，不能唯一确定融合权重。多视图诊断使用同一代次的 ORB 互相匹配，视差角至少 3 度，重投影误差小于 1 像素。匹配结果不作实测真值。

## 真机复跑

先构建当前分支的 swinlDebug 与 app debug，并安装同一版归档 APK。运行设备的 app_process 需要 debuggable 包、相同 Swin-S 计划、Android 36 平台以及 build-tools 35.0.0。脚本检查 App 是否还在使用相机或 NPU，若进程存在就退出，不强制停止正在运行的导航。

```sh
zsh tools/phone_replay/device.zsh "$SERIAL" "$APK" "$OUT/frames" "$OUT/device.csv" 2 ab
```

两轮交换串行和提前拟合的次序。每轮清空试验树，复用同轮内的观测，使用固定随机种子。check_device.py 检查顺序、帧数、深度、标签、置信度以及代价图哈希的可重复性。表中 frame 为导出顺序编号，frames.json 的 source_frame 为手机相机帧号。回放不向用户发导航指令，未运行实时相机、录像、路线播报或完整界面。处理时间只覆盖两路推理及地图计算。启动时间、丢定位、绘制与 A* 指标来自归档事件。

## D455f 同帧校正验证

```sh
python3 tools/phone_replay/d455.py "$D455_SESSIONS" "$OUT/depth"
zsh tools/phone_replay/device.zsh "$SERIAL" "$APK" "$OUT/depth" "$OUT/depth.log" 1 depth
python3 tools/phone_replay/depth_eval.py "$OUT/depth" "$OUT/depth-eval.json" "$TRAIN_SESSION_NAME"
```

输入包含多个 nav-* 目录，各含 640×480 的推理彩色图和对齐深度。指定一整次录制作为拟合集，其余录制作为独立测试。模型接收裁切到原图下方的 360×270 区域再缩放至 448×336，使用换算后的焦距。参考深度按同一区域裁切，误差按有效参考像素统计。候选校正只在离线脚本中使用。

## 运动和录像指标

summary.json 中的 motion 按已接受位姿计算相机三维旋转角速度，比较同一代次相邻帧保留下来的特征编号比例。只采用时间差不超过 200 毫秒且特征记录完整的相邻帧，这一筛选仅用于运动统计，不影响入图或位姿查询。结果不包含已经丢失位姿的时段。录像按相机段合并多个 MP4 的逐帧索引，记录最大采集间隔和超过 1.5 个目标帧周期的次数。方向变化取相同路线代次连续两次搜路成功时转向角之差的绝对值，折回 0–180 度，包含真实转弯。

## v58 自动改路线与时间分解

reroute_inference 列出语义推理进行期间收到 AUTO_REROUTE_SUCCESS 的观测，并给出其结果状态与是否曾绘制。该列表只统计有完整推理起止事件的观测。同一次导航自动更新路线时可以继续使用同一相机与 VINS 代次的观测。新目标生效前撤下旧指令。

timing_ms 按日志中实际存在的字段汇总毫秒数。capture_to_admit 是采集到提交语义队列的时间，waiting_for_model 是进入队列到开始准备模型输入的时间，queued 是地图任务提交至开始生成点云的时间，archive 还包含 cloud_record 和 local_delta。archive 不含后台完成整个文件写入的时间。注意不要将包含关系的项目重复相加。

## 高度边缘回放

在本目录使用 Python 3.10+、NumPy 和 Pillow 运行。只读取归档，不写入手机和地图。

```sh
python3 height_audit.py "$OUT/phone" --phone "$ARCHIVE"
python3 height_audit.py "$OUT/depth" --d455 "$D455_ARCHIVES" "$PAIRS"
python3 -m unittest test_height_audit
```

手机模式需要按格子中心投影的新格式，且包含同一投影时刻的手机显示图和规划图。先逐格重建并与归档比对，再保存 views.csv。front_red 统计前方 0.2–3 米、左右各 0.4 米的 15×5 个格心，代价大于 90。new_red 比较相邻归档的屏幕格位，含随相机运动移入的障碍。reachable 只检查能否从中心走到任意边界。sources.csv 列出中心高度触发时及其后同一观测的相邻一次投影所用的最高点。matched_frame 取同体素同类别最近的候选匹配帧，不能用来还原精确融合权重。

D455_ARCHIVES 是包含 nav-* 子目录的原始 D455f 归档根目录。PAIRS 是 d455.py 裁切并通过 device.zsh 的 depth 模式生成 .pred 的目录。逐组检查 RGB、深度、时间及焦距，导出 depth.csv。有拍摄时位姿的样本另做单帧几何投影。pairs.csv 的 known 只统计前方半径 3 米内、两路周围 3×3 都有高度的格次。ref 是 D455f 参考边缘，hit 是同格重合，lost 是原有重合在试验中消失。相机用共同针孔近似，使用 20 厘米体素中心，不运行多帧融合和规划。此处只比较几何边缘，不能当成实际障碍物漏检率。

original 为当前版本。median 在有效邻域内先对高度做中值滤波。guarded 只在周围表面比相机低约 0.8 米以上时尝试小幅平滑。low_side 去除低侧的部分边缘，paired 还要求相邻高侧保留边缘。各规则互相独立，未接入实时语音或控制。

## 跨帧高度核验

temporal_audit.py 在离线副本中试算。按不同推理帧累计证据，单个推理帧的多次位姿投影只计一次。记录和模型不会被修改。手机数据使用已经导出的单次导航目录。D455f 对照复用上节已核验的同图输入和 .pred，DEV 为本次新建的工作目录。temporal 模式在手机测试进程按拍摄顺序运行模型并导出原生树，按录制段清树。仅使用有采集位姿的输入，空观测不参与判断。

```sh
python3 temporal_audit.py "$OUT/rear" --phone "$ARCHIVE"
python3 temporal_inputs.py "$D455_ARCHIVES" "$PAIRS" "$DEV"
zsh device.zsh "$SERIAL" "$APK" "$DEV" "$OUT/trees.csv" 1 temporal
python3 temporal_audit.py "$OUT/compare" --device "$DEV" "$PAIRS" "$OUT/trees.csv"
python3 -m unittest test_temporal_audit test_height_audit
```

base 是归档原有的投影。center 只检查候选中心 3×3 像素，box 检查整个 20 厘米体素投影外接框再向外扩一个像素，moving 还要求相机在确认期间位移至少 10 厘米。后缀表示需要连续几次新观测。只检查相机轴向深度 0.25 至 3 米的旧体素。要求所有相应像素的深度有效且比体素远至少 20 厘米。只要检测到当帧深度落入该体素、占用概率上升、视野不足或遮挡，确认计数就失效。两次采集间隔超过 6 秒或代次切换时重置核验。上述数值是本次试验参数。

只有同一格还能找到别的表面时，才尝试以其替代被否定的高度。语义代价和安全膨胀保持原样。detail.csv 逐投影给出原规则和各试验的结果。candidates 是满足条件的三维格次，red 是显示图上取正前方 15×5 个格子的红格数。summary.csv 中三维格次按观测去重，红格数按投影累计。老版归档在原始屏幕格位上对比。ref_hits 指 D455f 参考深度在同一体素还有点，ref_10 要求至少 10 个点。conflicts.csv 在有冲突时列出逐格数据。D455f 的格内点数使用整块裁切深度，reference 列为体素中心投影对应的单像素，可能无有效深度。两者都不能直接作为物体个数或漏检率。
