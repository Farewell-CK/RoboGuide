# AgileX PiPER 明日真机 Bring-up 分阶段安全操作清单（Edge Host -> ThinkPad）

适用宿主机：直连 PiPER USB-CAN 与 Orbbec Gemini 336L 的 `aarch64` 边缘盒子（`aibox`，64 GB 内存），通过局域网 / Tailscale mTLS 接入 ThinkPad 上的 RoboGuide Controller（`:50051`）与 Artifact（`:8090`）。若宿主机底层库版本偏低，亦可在 Docker 容器中挂载 `--net=host --device=/dev/bus/usb` 运行最新 Python 环境。

> **物理安全硬红线（任何阶段不可违反）**
> 1. 机械臂底座必须用夹具/螺丝**刚性锁紧在工作台**，周围 0.7 m 半径清空易碎物，桌面急停按钮触手可及。
> 2. **严禁悬空时调用 `DisableArm`**：发生异常时优先用软件 `cancel`（保位锁止 `HOLD`）或先用手扶稳臂体再拍硬件急停。
> 3. 首日联调必须锁定 `--max-speed-percent 20`（默认 `15%`）与 `--z-min 0.040`。
> 4. `deploy/rg-piper-*.service` 默认不安装、不自启，必须完成 Stage 0–2 实机确认后再部署。

---

## Stage 0：宿主机只读预检与 CAN 只读探测（零上电动作 / 零写帧）

**目标**：确认边缘盒子内核 CAN 支持、ThinkPad 网络/时钟同步正常，且只读能收到 PiPER 反馈帧。

1. **安装独立机械臂核心包并执行边缘盒子与 ThinkPad 只读预检**：
   ```bash
   # 硬件驱动/运动学/视觉/标定脚本独立维护于 piper-workbench 仓库
   pip install -e ~/piper-workbench --no-build-isolation --no-deps
   cd ~/piper-workbench
   bash scripts/host_preflight.sh --thinkpad-host <THINKPAD_IP_OR_TAILSCALE>
   ```
   - 确认输出中 `can`、`can_raw`、`gs_usb` 均为 `OK`（若 Jetson 缺 `gs_usb`，按脚本打印的 L4T 内核模块编译指引补齐）。
   - 确认 ThinkPad `:50051`、`:8080` 可达，且本机与 ThinkPad 时钟偏移 `< 500 ms`（否则先用 `chrony`/`ntp` 同步，避免 `state_exports` 判 Stale）。

2. **配置 USB-CAN `can0`（1 Mbps）**：
   ```bash
   # 先预览命令
   bash scripts/setup_can.sh --dry-run can0 1000000
   # 确认后执行（不发送任何运动帧）
   sudo bash scripts/setup_can.sh can0 1000000
   ```
   - 记下脚本输出的 USB serial / bus-info，按提示写入 `/etc/udev/rules.d/99-agilex-piper-can.rules` 固定设备名。

3. **上电 PiPER（不使能运动）并执行严格只读探针**：
   ```bash
   python3 scripts/piper_probe.py --can-channel can0 --mode auto --duration 3.0
   ```
   - 核对输出：
     - 收到连续 CAN RX 帧（`0x2A1`, `0x2A5`–`0x2A8`, `0x251`–`0x256`, `0x261`–`0x266`）；
     - 6 轴关节角读数合理、母线电压约 `24 V`、各电机故障码为 `0`；
     - 夹爪当前开口与物理状态一致（已实测本机夹爪物理行程 `0.0 -> 102.6 mm`，适配器默认 `--gripper-max-m 0.095`）。
   - **通过标准**：所有 6 轴反馈正常、无故障码、零异常掉帧。

---

## Stage 1：空载 15% 限速单关节微动与 Cancel 保位急停验证

**目标**：验证单关节极小幅度受控运动、软限位/围栏拦截，以及运动中 `cancel` 确实**保位锁止不坠臂**。

1. **启动适配器（前台运行，便于实时看日志，限速锁定 15%）**：
   ```bash
   python3 -m piper_arm_adapter \
     --backend piper_sdk \
     --can-channel can0 \
     --host 127.0.0.1 \
     --port 18210 \
     --max-speed-percent 15 \
     --default-speed-percent 10 \
     --z-min 0.050
   ```

2. **检查只读健康与状态**：
   ```bash
   curl -s http://127.0.0.1:18210/v1/health | python3 -m json.tool
   curl -s http://127.0.0.1:18210/v1/state | python3 -m json.tool
   ```

3. **验证越界拦截（不应产生任何动作）**：
   ```bash
   curl -s -X POST http://127.0.0.1:18210/v1/executions \
     -H 'Content-Type: application/json' \
     -d '{"invocation":{"operation":"manipulation.move_joint@v1","attempt_id":"stage1-oob","execution_generation":1,"parameters":{"j1":0.0,"j2":2.7,"j3":-0.3,"j4":0.0,"j5":0.5,"j6":0.0,"speed_percent":10}}}'
   ```
   - 预期返回 `"state":"FAILED","rejected":true` 且报错含 `TABLE_Z_MIN_VIOLATION`，机械臂完全不动。

4. **空载单关节微动（以当前角度为基础，仅动 `joint1` ±0.10 rad / ~5.7°）**：
   - 先用 `/v1/state` 读取当前安全位姿，手放在急停附近，下发微幅 `manipulation.move_joint@v1`（`speed_percent: 10`）。
   - 观察转动方向、平滑度与停稳后 `/v1/state` 中的 `holding: true`。

5. **验证运动中 Cancel 保位急停（绝不坠臂）**：
   - 下发 `speed_percent: 5` 的缓慢移动至 `home`，运动途中立即调用：
     ```bash
     curl -s -X POST http://127.0.0.1:18210/v1/executions/cancel \
       -H 'Content-Type: application/json' \
       -d '{"execution_id":"<EXECUTION_ID>"}'
     ```
   - **通过标准**：
     - 机械臂**立即稳稳悬停锁止**（无下坠、无掉力矩）；
     - 响应中 `"held_without_disable": true`，`/v1/state` 中 `disable_arm_calls == 0`；
     - `/v1/executions/safe-state` 出现 `safe_state: true`、`assurance: "device-observation"`。

---

## Stage 2：示教录点（`poses.yaml`）与安全回零验证

**目标**：针对真实工作台与小车/机器狗交接位录好 7 个语义位姿，零改代码验证完整流程。

1. **停止前台适配器，按下机械臂硬件示教键进入拖动示教**。
2. **运行交互录点脚本**：
   ```bash
   python3 scripts/record_poses.py --can-channel can0 --output /etc/roboguide/piper-poses.yaml --z-min 0.040
   ```
   - 依次拖拽并录入：`rest`、`home`、`ready`、`pick_above`、`pick`、`place_above`、`place`。
   - 脚本会实时做 URDF 软限位与 `z_min` 电子围栏校验，越界自动拒绝并提示微调。
3. **退出拖动示教，重启适配器（指向 `/etc/roboguide/piper-poses.yaml`，`--max-speed-percent 20`）**：
   - 依次测试 `manipulation.home@v1`（`pose: "home"`）-> `manipulation.gripper@v1`（`open` / `close`）-> 空载 `manipulation.pick_and_place@v1`（`speed_percent: 15`）。
   - 若微调点位，直接更新 YAML 后调用 `POST /v1/poses/reload` 热重载。
4. **测试安全归位与失能**：
   ```bash
   curl -s -X POST http://127.0.0.1:18210/v1/safe-disable \
     -H 'Content-Type: application/json' \
     -d '{"confirm_safe_disable": true, "park_first": true, "speed_percent": 10}'
   ```
   - 确认先缓慢回到 `rest` 停稳后才执行 `DisableArm`。

---

## Stage 2.5：Orbbec Gemini 336L 眼在手外标定与视觉抓取干跑（零误撞保护）

**目标**：固定好 Gemini 336L（俯视/斜俯视工作台，视野覆盖抓取区与小车/机器狗交接区）后，在 10 分钟内完成相机探针、手眼标定与零动作干跑验证，再进入实机视觉抓取。

1. **相机只读探针（零 CAN 通信、零机械臂动作）**：
   > 注意：经检查 `aibox` 上当前常驻 `robonix_lite3_ros` 容器且内部循环拉起 `orbbec_camera gemini_330_series.launch.py`。插上 Gemini 336L 前若发现该容器在运行，先执行 `docker stop robonix_lite3_ros` 避免抢占 Orbbec USB 设备（宿主机已配置 `/etc/udev/rules.d/99-obsensor-libusb.rules` 免 `sudo` 权限）。
   ```bash
   python3 scripts/camera_probe.py --camera gemini336l --save /tmp/gemini_snap.png
   ```
   - 核对输出 `intrinsics`、`depth_valid_ratio > 0.7`、`center_p_cam_m` 距离合理，且 `/tmp/gemini_snap.png` 清晰覆盖桌面抓取区。

2. **生成打印 ArUco 标定码并执行眼在手外标定（严格只读 CAN，不使能电机）**：
   ```bash
   # 生成可打印的 DICT_4X4_50 0 号码（打印或贴在硬纸板上，由夹爪稳固夹持）
   python3 scripts/calibrate_hand_eye.py --generate-aruco-png /tmp/aruco_0.png --marker-id 0

   # 机械臂进入硬件拖动示教模式后，在桌面左/右/近/远/低/高采样 8~10 个 3D 点
   python3 scripts/calibrate_hand_eye.py \
     --can-channel can0 \
     --marker-id 0 \
     --min-samples 8 \
     --output ~/roboguide-piper/hand_eye.yaml
   ```
   - **通过标准**：标定 `RMS error < 10 mm`（默认超过 `15 mm` 自动拒绝写入）。

3. **带视觉启动适配器并做零动作干跑验证（`/v1/vision/detect`）**：
   ```bash
   python3 -m piper_arm_adapter \
     --backend piper_sdk \
     --can-channel can0 \
     --poses /etc/roboguide/piper-poses.yaml \
     --camera gemini336l \
     --detector color_blob \
     --hand-eye ~/roboguide-piper/hand_eye.yaml \
     --max-speed-percent 15 \
     --default-speed-percent 12 \
     --z-min 0.045 \
     --gripper-max-m 0.095
   ```
   - 桌面放一个红色方块，调用干跑接口（**不会驱动电机**）：
     ```bash
     curl -s -X POST http://127.0.0.1:18210/v1/vision/detect \
       -H 'Content-Type: application/json' \
       -d '{"target_object": "red cube", "solve_ik": true}' | python3 -m json.tool
     ```
   - 用尺子大致核对返回的 `p_base_m`（相对底座中心的 X/Y/Z，误差应 `< 1 cm`），且 `grasp_plan.reachable == true`、`grasp_pos_error_mm < 1.0`。

4. **受控低速实机视觉抓取（12% 速度，手放急停旁）**：
   - 先用 `manipulation.move_cartesian@v1` 悬停到目标正上方 `z + 0.09 m` 肉眼确认对齐无偏；
   - 再下发 `manipulation.pick_object@v1`（`target_object: "red cube"`, `speed_percent: 12`），验证完整抓取 -> 托盘放置 -> 安全回 `home`。
   - 若要开放词表任意物体抓取，可将 `--detector color_blob` 切换为 `--detector vlm_http --vlm-url <OPENAI_COMPAT_URL> --vlm-model <MODEL>`（例如本地 64 GB 内存盒子部署的 Qwen-VL 服务或云端接口）。

---

## Stage 3：接入 ThinkPad RoboGuide 集群与 `F5` 异构接力联调

**目标**：通过零内核改动的 `roboguide-node` 将 PiPER 接入线上 ThinkPad Controller，支撑论文 `F5` 异构实验。

1. **渲染生产配置并离线校验**：
   ```bash
   sed -e 's|__NODE_ID__|piper-arm-01|g' \
       -e 's|__CONTROLLER_ENDPOINT__|http://<THINKPAD_IP>:50051|g' \
       -e 's|__ADAPTER_ENDPOINT__|http://127.0.0.1:18210|g' \
       -e 's|__NODE_STATE_DIR__|/var/lib/roboguide/piper-arm-01|g' \
       /opt/roboguide/scenarios/piper-arm-f5/node.piper.toml.template \
       > /etc/roboguide/node.piper.toml

   roboguide-node --validate /etc/roboguide/node.piper.toml
   roboguide-node --validate /etc/roboguide/node.piper.toml \
     --plan /opt/roboguide/scenarios/piper-arm-f5/mission-piper-smoke.json
   ```
2. **先在前台启动 `roboguide-node /etc/roboguide/node.piper.toml`**，在 ThinkPad 上验证：
   ```bash
   curl -s http://127.0.0.1:8080/v1/inventory | python3 -m json.tool
   ```
   - 确认 `piper-arm-01` 在线且 4 项 `manipulation.*@v1` 能力均为 `READY`。
3. **先跑单机 `mission-piper-smoke.json`，再联调 `mission-f5-heterogeneous-relay.json`**（移动节点抵达工作台 -> 因果解锁 PiPER 抓取递送 -> 移动节点出发）。
4. **全部人工验证通过后**，如需常驻再按 `deploy/rg-piper-*.service` 顶部注释手动安装启动 systemd 服务。
