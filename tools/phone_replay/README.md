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
