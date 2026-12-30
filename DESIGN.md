# ThinkSmart HomeView — 系统概要设计文档（交接版）

> **配套文档**：产品功能与交互边界见 `REQUIREMENTS.md`；本地运行与真机部署速查见 `README.md`；语音能力唯一事实源见 `backend/voice_capabilities.yaml`。

---

## 1. 总体架构与技术栈

本项目采用 **Vue 3 SPA + Python FastAPI 同源托管 + `greetd / sway / WebKitGTK 6.0`** 的极简无 Rust 架构：

```text
[设备端 1280×800]  greetd (tty1) ─▶ sway (Wayland) ─▶ WebKitGTK 6.0 ────┐
                                                                        ├──▶ http://<host>:8765
[手机/PC 局域网]    任意浏览器（扫码/设置/搜歌） ─────────────────────────┘         │
                                                                                  ▼
                                                                 Python FastAPI 单体后台
                                                        (托管 frontend/dist + REST API + /ws)
                                                                        │
              ┌───────────────────────┬───────────────────────┬─────────┴──────────┐
              ▼                       ▼                       ▼                    ▼
       硬件与网络层             音乐与音频层            语音元数据引擎          外部轻服务
   VCNL4200 (I2C/IIO)        pyncm + mpv IPC       sherpa-onnx KWS (int8)   Open-Meteo 天气
   背光 / wpctl / nmcli     PipeWire S16LE / BT      百炼双协议流式 ASR       Home Assistant (可选)
   bluetoothctl / halt      (Mac 无mpv浏览器回退)   百炼 qwen3-tts-flash     百炼/OpenAI兼容大模型
```

### 1.1 技术栈定稿
| 层级 | 选型 | 职责与选型理由 |
| :--- | :--- | :--- |
| **系统底座** | Ubuntu 24.04 ARM64（主线内核 6.19，`rickx/ubuntu-thinksmart`） | 扬声器、双麦、蓝牙、VCNL4200、双频 Wi-Fi 与 USB 急救网卡全部调通；部署后需卸载 KDE/SDDM 释放 eMMC 空间。 |
| **显示与合成** | `greetd` + `sway` + `WebKitGTK 6.0`（`deploy/kiosk/launch-kiosk.py` + `thinksmart-kiosk.py`） | `greetd` 在 `tty1` 自动拉起极简 `sway`（原生 `DSI-1 transform 270` 横屏 + 触控映射 + 物理音量键联动；启动后核验 Sway 输入设备，必要时补发 udev add 事件）；GTK4 NGL + WebKitGTK 经 Freedreno OpenGL ES 和 DMA-BUF GPU 加速，纯 Wayland 全屏打开 `http://127.0.0.1:8765`。内置后端就绪等待、断线重试和渲染失效自动回退。 |
| **前端 UI** | **Vue 3 (`<script setup>`) + TypeScript + Vite + Tailwind CSS v4 + Pinia** | 细粒度响应式对 APQ8053 友好；打包产物 `frontend/dist/` 约 110 kB gzip JS 与 15 kB gzip CSS，由 FastAPI 直接同源托管。 |
| **本地后台** | **Python 3.12/3.13 + FastAPI + asyncio + WebSocket** | 监听 `0.0.0.0:8765`（非本机写操作可选 PIN 保护），统一承载静态前端、硬件控制、音乐、天气、HA 与语音 Agent。 |
| **音频总线** | **PipeWire + WirePlumber 0.4 (`55-thinksmart-s16.lua` + `55-thinksmart-bluetooth.lua`) + `pipewire-alsa` + BlueZ** | 通过 WirePlumber 0.4 优先级 `<90`（早于 `90-enable-all.lua`）的 Lua 规则将 `cd-18781y` 扬声器与双麦锁定 `S16LE / 48 kHz / 2ch`（修复上游 `99-cd18781y-alsa.lua` 节点名落空且晚于 `90-enable-all.lua` 导致 `S24` 近乎无声及功放 546–650 ms 休眠吞音问题）；限制蓝牙仅启用 A2DP 角色并禁用 `bluez_input.*` 防劫持双麦；通过独立 `parec` 客户端读取内置扬声器 monitor，在后端用 SpeexDSP 执行双麦 AEC。 |

---

## 2. 硬件约束、资源预算与刷机交接要点

### 2.1 内存预算（2 GB RAM + 1 GB zram）
| 组件 | 预计常驻内存 | 控制要点 |
| :--- | :--- | :--- |
| Linux 内核 + systemd + PipeWire + BlueZ | ~270 MB | 普通用户 `ubuntu` + `loginctl enable-linger` |
| `greetd` + `sway` + `WebKitGTK 6.0` | ~310–350 MB PSS（GPU 合成模式实测） | `GSK_RENDERER=ngl` + `FD_MESA_DEBUG=sysmem,noubwc` + `WebKit=always`（DMA-BUF GPU 合成），配合 `WEBKIT_SKIA_ENABLE_CPU_RENDERING=1`（4 核 CPU Skia 瓦片光栅化）彻底消除 Adreno 506 `SkiaGPUWorker` GPU Fault 并节省 ~150+ MB 共享内存；GPU 无响应 35 秒回退软件模式，检测到 Sway `GL_CONTEXT_LOST` 时自动重启 Sway 恢复。 |
| Python FastAPI + `sherpa-onnx` int8 KWS + IIO 轮询 | ~160–210 MB | 单进程 asyncio；KWS 单推理线程避免 ONNX Runtime 多线程空转，默认左麦单路，双路模式批处理 ready streams |
| `mpv` 播放进程 | ~30–50 MB | 空闲极低，播放平稳 |
| **合计** | **~0.90–1.10 GB（GPU 模式待机实测约 1.1 GiB 已用）** | 配合 **1 GB zram**，实测保留 ~750+ MiB 物理可用余量，不 OOM |

### 2.2 磁盘预算（8 GB eMMC，实际可用 ~7.2 GB）
| 组件 | 预计占用 | 控制要点 |
| :--- | :--- | :--- |
| 精简后的 Ubuntu 24.04（卸载 KDE Plasma/SDDM） | ~2.2–2.6 GB | `apt purge plasma-* kde-* sddm*` + `autoremove --purge` |
| `greetd` + `sway` + `WebKitGTK 6.0` + `mpv` + `bluez` 依赖 | ~0.8 GB | 安装带 `--no-install-recommends`（含 `fonts-noto-cjk` 与 `pipewire-alsa`） |
| Python `.venv` + `sherpa-onnx` 模型 + `frontend/dist/` | ~0.45 GB | 清理 pip 缓存，仅留 int8 ONNX 模型文件 |
| `journald` 日志与运行临时文件 | ~0 GB（默认纯内存） | `journald` 设为 `Storage=volatile` + `RuntimeMaxUse=16M`（驻留 `/run/log/journal` tmpfs，不写 eMMC）；禁用 `apport`/`systemd-coredump` 防止崩溃转储塞满 eMMC 与拖死 2 GB RAM；`deploy/systemd/tmp.mount` 将 `/tmp` 挂载为 `192M` 限额 `tmpfs`（重启生效）；WebKit HTTP 缓存、`/tmp/kiosk.log`、相册缩略图与 TTS 流式音频均落在内存或 `tmpfs`。仅在用户主动打开设置页「调试日志写入本地存储」时，向 `backend/logs/debug.log` 写入上限 4 MB 的轮转日志 |
| **合计 / 剩余可用** | **~3.4–3.8 GB / 剩余 >3.2 GB** | 防止 eMMC 满载触发只读或加速损耗 |

### 2.3 ThinkSmart View（CD-18781Y）真机硬件避坑清单
1. **Bootloader 与刷机**：原厂 `aboot` 锁死（严禁在原厂 fastboot 执行 `fastboot oem unlock-go`），首次刷机或干净重刷统一走高通 **EDL 9008**（`bkerler/edl`）。
2. **Apple Silicon Mac EDL 线材与权限**：
   * 禁止 C-to-C 线直连，必须用 `纯 USB-C 转 USB-A 转接头` + `数据型 USB-A 转 USB-C 线`；
   * macOS「隐私与安全性 → 允许配件连接」设为 **始终**；
   * 进 EDL 手法：`edl printgpt` 挂起等待 → 拔圆口电源**静置 30 秒** → 插 USB → **按紧音量+和音量−** → 插电源 → 看到 `Device detected :)` 后松手；
   * 修改分区前必须保留原厂整盘备份（`stock-full-emmc.bin`）。
3. **Wi-Fi（Qualcomm QCA9379 SDIO / `ath10k_sdio`）、时区与蓝牙共存**：芯片为高通 QCA9379 SDIO（`ath10k_sdio` + `ath10k_core`），支持 2.4/5 GHz 双频；部署脚本通过 `deploy/modprobe/99-thinksmart-regdom.conf`（`options cfg80211 ieee80211_regdom=CN`）+ `iw reg set CN` 持久化中国监管域以确保国内 5 GHz 高信道（149–165）重启后仍可扫描，通过 `deploy/network/99-wifi-powersave-off.conf` 关闭 NetworkManager Wi-Fi 省电，通过 `deploy/systemd/thinksmart-wifi-watchdog.timer`（每 90 秒网关保活，连续 3 次不通且 ARP 也未证实网关可达时重连，动手前复核原连接 UUID、接口状态与网关，用户如果已换网则退出）防止企业 AP 长时间空闲踢出（`Reason 4=DISASSOC_DUE_TO_INACTIVITY`）后 `ath10k_sdio` 触发 `failed to install key -110` 进入假死状态，并通过 `deploy/ssh/99-thinksmart-ipqos.conf`（`IPQoS none`）避免企业 Wi-Fi WMM / `ath10k_sdio` 丢弃 DSCP 标记的 SSH 包；同时通过 `timedatectl set-timezone Asia/Shanghai` 与 `deploy/systemd/99-thinksmart-timesync.conf`（阿里云/腾讯云 NTP）修正 `rickx` 镜像默认的 `Europe/Rome` 时区；优先使用 5 GHz 减少与蓝牙的 2.4 GHz 干扰。注意必须禁用 KDE Neon 滚动源 `plasmon.sources`（防止误将 PipeWire 滚升至 1.6.x 与 `wireplumber 0.4.17` 冲突变成 `auto_null`），且不要随意升级/覆盖 `rickx` 定制内核及树外 `clang-18` KCFI 模块（`snd-soc-tas5782m-dbg.ko`、`ath10k_core.ko`）。
4. **冷开机、崩溃风暴与音频真机避坑**：
   * 必须禁用 `getty@tty1.service`；`greetd` 通过 `/bin/bash` 运行 `deploy/kiosk/launch-sway.sh`，等待 `/dev/dri/card0` 就绪后再拉起 `sway`。部署时保留脚本执行权限，避免同步后冷开机黑屏；
   * FD506 的 Ubuntu Mesa 25.2.8 GMEM 多重采样深度/模板缓冲区计算可导致无界循环，且 WebKitGTK 2.52.6 的 `SkiaGPUWorker` 线程在交互切页时易触发 Adreno 506 `a5xx_irq` ring-2 GPU Fault 并导致 Sway 报 `GL_CONTEXT_LOST` 冻结。Kiosk 默认采用 `GSK_RENDERER=ngl` + `FD_MESA_DEBUG=sysmem,noubwc` + `WebKit=always`（保留 GTK4/Sway/WebKit 全链路 GPU 合成与 DMA-BUF），同时启用 `WEBKIT_SKIA_ENABLE_CPU_RENDERING=1`（4 线程）避开 `SkiaGPUWorker` 硬件故障路径，实测 108 次高频切页/播放/黑胶压测 0 次 GPU Fault 且节省 >150 MB 共享内存；同时守护器监测 `/tmp/kiosk.log` 的 `GL_CONTEXT_LOST`，一旦合成器上下文丢失自动退出 Sway 由 `greetd` 拉起恢复。参见 [Rickx 真机验证报告](https://github.com/rickx/ubuntu-thinksmart/blob/main/research/video/analysis/fd506-gmem-msaa-fix-2026-10-30.md)。
   * Kiosk 启动器通过 WebKit 可见页双帧回调和隐藏页脚本响应更新运行时心跳，GPU 进程退出异常或 35 秒未回复时清理其子进程并重新以 Cairo 软件渲染启动（软件模式不启心跳且异常退出自动重启）；回退模式使用相同持久化浏览器会话目录。部署脚本同时禁用并屏蔽上游系统级 `screen-wake.service`，防止其绕过后端直接改写背光导致息屏状态脑裂。
   * 真机 WebKitGTK 2.52.6 / GTK 4.14.5 验证：从待机、音乐、设置三页循环切换 4 次并记录点击到两个 `requestAnimationFrame` 回调的耗时，去除首轮后的中位值由 Cairo 199 ms 下降到 NGL/sysmem 124 ms，P95 从 606 ms 下降到 337 ms。首次进入音乐页仍受冷启动和图片加载影响。通过真实 Sway 截图检查页面、息屏和亮屏；暂停 WebProcess 后成功触发软件回退，重启 greetd 后重新进入 GPU 模式。
   * 必须禁用 `apport`、`systemd-coredump`（`deploy/systemd/99-no-coredump.conf`）与 KDE `baloo` 索引器，避免 Plasma 阶段 `baloo_file_extractor` 循环崩溃引发 `apport` + coredump 内存/CPU 死亡螺旋（实测可在无 swap 时将负载拉至 30+ 并写满 77 MB 转储）；
   * 必须通过 `deploy/wireplumber/55-thinksmart-s16.lua`（优先级 `55 < 90`，确保在 `90-enable-all.lua` 调用 `alsa_monitor.enable()` 之前加载）按节点前缀 `alsa_output.platform-c051000.*` / `alsa_input.platform-c051000.*`（真机 PipeWire 1.0.5 节点名为 `HiFi__hw_cd18781y_0__sink` / `HiFi__hw_cd18781y_1__source`）强制 `S16LE`、禁用 `mmap` 并禁用扬声器空闲休眠；同时通过 `deploy/wireplumber/55-thinksmart-bluetooth.lua` 限制蓝牙仅走 A2DP 角色并禁用 `bluez_input.*` 防劫持双麦；通过 `deploy/systemd/tas5782m-preinit.service` 以 1 秒 S16LE 静音流替代上游 `Front_Left.wav` 预热功放（消除开机播报 `"Left"`）；移除 PipeWire echo-cancel 模块配置（虚拟 sink 和独立 monitor-mode 两种方式均曾触发高通 `q6asm-dai` 报 `-22` 并使声卡掉回 `off`）；后端使用独立扬声器 monitor 订阅和 SpeexDSP 软件 AEC，保持原生采音设备、硬件格式和默认输出；
   * **中文字体缺文件避坑**：`rickx/ubuntu-thinksmart` 为压缩根分区体积裁剪了 `/usr/share/fonts/opentype/noto/` 目录，但 `dpkg` 仍标记 `fonts-noto-cjk` 已安装，导致 WebKitGTK 界面中文渲染成方块（`fc-list :lang=zh` 为空）；部署脚本检测 `fc-list :lang=zh` 为空时自动卸载空壳 `fonts-noto-cjk-extra` 并 `apt-get install --reinstall fonts-noto-cjk && fc-cache -fv`。
5. **安全关机**：设备无物理电源键，插电执行 `poweroff` 会自动重启，必须使用 `sudo systemctl halt`，黑屏后等待 10 秒再拔电。

---

## 3. 核心模块技术设计

### 3.1 硬件控制与权限（`backend/app/services/hardware.py`）
* **VCNL4200 接近亮屏与环境光自动调光**：参考 Rickx 用户态 I2C 方案，探测 i2c-0（兼容经芯片 ID 验证的 i2c-3），校验 ID 0x1058，息屏时启用 200 mA 脉冲红外，亮屏时关闭 PS；ALS 仅自动亮度开启时启用，按 0.024 lx/count 换算。若内核已绑定 VCNL4200 IIO 则沿用其接口，避免 I2C 冲突。运行亮度独立于用户配置；息屏采用暗背光值 10 保持 DSI 活跃；后端统一管理空闲计时，本机触控与音量键刷新活动时间。
* **蓝牙音箱与双模式音频输出**：
  * 通过 `bluetoothctl` 实现扫描、配对、信任、连接与断开；
  * 通过 `pactl` 列出并切换 PipeWire 默认 Sink，同步调用 `mpv_player.set_audio_device()` 实时切流。切换串行执行，播放器切换失败时恢复此前的默认 Sink，定期重新协调实际输出与配置；
  * **本机扬声器**使用 PipeWire S16LE 原生输出；蓝牙音箱按目标 MAC 匹配 A2DP Sink，掉线后自动回落本机。历史 AEC 音频输出配置自动迁移；内置双麦与蓝牙输出独立选择。
* **系统权限模板**（均已提供在 `deploy/`）：`udev` 背光与 I2C 规则、`polkit`（`deploy/polkit/45-thinksmart-networkmanager.rules` 放行 `netdev` 组在 `systemd --user` 后端内免密码执行 `nmcli` Wi-Fi 主动扫描、开放/加密/隐藏网络连接与系统级配置持久化）、`sudoers` 仅放行 `systemctl halt/reboot` 与 `udevadm trigger`（冷开机输入事件补发）免密。
* **Wi-Fi 连接管理**：按实际 SSID 和配置 UUID 匹配已保存网络，串行执行连接。输入新密码时先验证独立配置；成功连接并确认系统级持久化后清理同一 SSID 的旧配置。若连接失败，保留原配置并尝试恢复原连接。扫描失败与持久化失败在界面显示相应反馈。

### 3.2 网易云音乐与播放引擎（`netease.py` + `mpv_player.py`）
* **`pyncm` 适配与会话持久化**：因 PyPI 原包下架，`pyproject.toml` 已锁定公开镜像 `zixing131/pyncm`（`1.3.7`）；扫码登录通过 `WeapiCryptoRequest` 实现，使用 `segno` 后端生成离线 SVG 矢量二维码；登录成功后通过 `DumpCurrentSessionAsString()` 持久化至 `backend/.netease_session`（`0600` 权限），重启自动恢复账号、每日推荐与个人歌单。
* **`mpv` 常驻长连接 IPC**。单条 Unix Socket 异步读循环监听 `time-pos`、`duration`、`pause`、`file-loaded` 与 `end-file`（按 `list`/`single`/`shuffle` 播放模式自动切歌）。限量查找音源在播放锁外执行，原生加载才持有播放锁。停播、新播放请求和退出会取消旧任务，迟到音源不会启动播放。原生加载被取消时由加载任务广播停止状态，所有客户端同步更新。自动连播持有前一轮的代际，防止旧 EOF 抢占用户操作。加载失败向调用端返回错误。`duck()` / `unduck()` 用引用计数在最后一个语音请求结束时还原音量。
* **开发机回退机制**：未安装 `mpv` 时（如 macOS 开发机），`status()` 透出 `stream_url` 与 `mpv_available: false`，前端自动用浏览器 `<audio>` 播放并同步进度与歌词；Linux 真机安装 `mpv` 后自动切回纯 `mpv` 播放。

### 3.3 元数据驱动语音交互架构（SSOT）
本项目最核心的工程规范是 **语音能力单一事实源（`backend/voice_capabilities.yaml`）**：

```text
backend/voice_capabilities.yaml (唯一事实源，校验成功后整份热加载)
        │
        ├──▶ CapabilityRegistry.build_tool_schemas()     ──▶ 大模型 Function Calling tools
        ├──▶ CapabilityRegistry.build_capability_summary()──▶ 动态 System Prompt 能力清单
        ├──▶ CapabilityRegistry.match_fast_path()         ──▶ 本地快捷规则
        └──▶ GET /api/voice/capabilities                  ──▶ 设置页实时展示全部语音能力
```

* **强制同步规范**（已固化于 `.agents/rules/project-sync-rules.md`）：凡变更需求、UI、部署或后端控制接口，必须同步更新 `REQUIREMENTS.md` / `DESIGN.md` / `DEPLOY.md` / `README.md`、`backend/voice_capabilities.yaml` 及 `voice_agent.py` 中同 `id` 的执行分支，并及时清理过时内容。
* **端到端语音闭环**：
  1. **常驻唤醒与远场声学前端（`voice_listener.py` + `audio_frontend.py`）**：见下方 **3.4 远场双麦声学前端与语音会话**，Linux 真机优先通过 PipeWire ALSA 桥采集内置双麦，KWS 与 ASR 分流处理；
  2. **固定应答与屏幕唤醒**：唤醒命中 → `mpv.duck()` → 后端恢复背光并刷新空闲计时 → 浮层弹出 → **先播完本地固定文件 `backend/assets/wake_ack.wav`（「我在哦」，期间持续喂入 AEC 维持滤波器收敛）再立即收音**；
  3. **远场神经 VAD 断句、1 秒预卷按需连云、沉默轻提示与识别后固定应答**：使用 `sherpa-onnx` 内置 **Silero VAD**（模型缺失时自动回退自适应能量 VAD）捕捉远场弱语音。唤醒时预建 TLS/WebSocket，检测到人声才初始化识别任务并发送预卷帧，起始静音超时与开口后最大时长独立计时。未检测到人声或 ASR 返回为空时，静默收起浮层并轻响 `backend/assets/dismiss_chime.wav`。需要请求云端大模型时，并行播放本地 `backend/assets/asr_ack.wav`，并提前发起 TTS 流式请求，在写出首帧音频前同步等待 `asr_ack` 播完。
  4. **阿里云百炼业务空间双协议流式 ASR（`asr_client.py`）**：
     * 统一解析业务空间专属域名（`{WorkspaceId}.{region}.maas.aliyuncs.com`，留空自动从 `llm_base_url` 提取）；
     * 原生维护两套独立 WebSocket 协议：**`fun-asr-realtime`**（`/api-ws/v1/inference`，抗噪强）与 **`qwen3-asr-flash-realtime`**（`/api-ws/v1/realtime`，实时拼接 `text + stash`，中英混说纠错强）；严格要求最终确认转写，拒绝未定稿的 `partial` 误执行指令；
  5. **无状态意图引擎 + 可打断流式高保真 TTS（`voice_agent.py` + `tts_service.py`）**：
     * `VoiceListener` 独占音频生命周期（`mpv.duck/unduck`、打断任务句柄与 TTS 播报），`VoiceAgent` 专注无状态意图路由与工具执行，系统提示词读取蓝牙和 HA 的缓存，采用所选模型及端点的推理默认行为；
     * 本地快捷规则和大模型工具共用能力参数校验。无效 JSON、错误类型或越界参数在调用实际设备前返回错误。YAML 失效时沿用上一版有效定义。全部常用控制工具（含 HA 控制、系统查询与音频列表）均返回确定性 `spoken` 口语回复，避免无谓的第二次大模型往返。
     * 百炼 **`qwen3-tts-flash`** SSE 播放与应答音频生成共用 24 kHz PCM 解码，按 RIFF chunk 边界剥离可能跨 SSE 包的 WAV 头。真机把 PCM 流式送给 `pw-cat`，应答重生成成功后原子替换原文件。

### 3.4 远场双麦声学前端与语音会话

真机使用 Rickx 的 UCM2 HiFi 路由和 WirePlumber 0.4，内置扬声器和 DMIC 锁定 S16LE / 48 kHz / 2ch。PipeWire ALSA 桥以 16 kHz 提供采集数据。Rickx 的 UCM 为 TX1/TX2 设置数字增益，设备采音初始化后实测可能回落至 84（0 dB），导致唤醒成功但 VAD 漏检。后端通过事件驱动 `pactl subscribe`（替代 5s 轮询）监听音频拓扑变化，在采音流打开及声卡/源变化时使用 `amixer cget/cset` 将两个控制恢复至 105（+21 dB）。PipeWire echo-cancel 模块的虚拟 sink 和 monitor-mode 实验均曾触发 q6asm-dai 故障。针对单扬声器硬件，后端通过独立 `parec --channels=1` 读取原生扬声器 monitor 的 16 kHz 单声道参考，用 SpeexDSP 20 ms 帧、240 ms 单参考自适应滤波（`nb_speakers=1`，算力减半且消除立体声非唯一性）消除回声；残余延迟校准采用 FFT 互相关，参考仍新鲜且数字静音时跳过 Speex 计算。空闲挂起时保留 monitor 连接，参考过期便回落原生双麦。渲染持续进行且超过 2 秒取不到参考时关闭并在常规检查周期重连。PipeWire 订阅 EOF 后退避重连，每次接入先复核路由与增益，事件合并时保留 source/card 变化。

- 待机默认使用左麦单路 KWS（`mono`），可切换双麦独立并行（`dual_channel`）或双麦混合单路（`broadside`）。KWS 预处理和解码在同一次工作线程调用中完成。双声道 1 秒环形缓冲用于唤醒时的 512 点分帧 STFT GCC-PHAT 定向（避免 131k 点 IFFT 尖峰）。双麦间距为 70 mm，对应 16 kHz 下最大约 3.27 个采样点。定向接受门槛为峰值比 1.4、对齐后双麦相关性 0.30。随后使用周期平方根汉宁窗 STFT 波束成形（VAD 门控追踪）、相干后滤波、软限幅 AGC（抬升 5 米弱人声至工作电平）、可选懒加载 GTCRN 降噪和 Silero VAD。
- 唤醒后在播放固定应答期间异步建立百炼 TLS/WebSocket。Silero 确认有人声后才建任务并发送最长 1 秒预卷与实时 PCM，静默或取消会回收预连。预连首包失败时，在没有消耗 PCM 的前提下冷连一次。Fun-ASR 等待 `task-started`，Qwen 的预连等待 `session.updated`。识别全过程上限 35 秒，最后一帧后最多等待 8 秒，实时文本只用于显示，最终结果才进入指令处理。
- 原生采音由同一个设备租约管理设备选择、PortAudio 打开和关闭及 AEC 清理。常驻唤醒已开始打开设备时，本机点麦进入常驻流。模型仍在加载或常驻流未准备好时，走一次性采音；竞争请求立即收到忙碌结果。取消工作线程的原生调用时，等设备释放后再交接。浏览器在安全上下文中使用 AudioWorklet，生成经过抗混叠重采样的 16 kHz 单声道 PCM WAV，独立于本机阵列与 AEC。普通局域网 HTTP 保留本机点麦和文字输入。
- 切换到文字命令、浏览器录音或新一轮唤醒时，交接遵循下方工程约束。静默、错误和用户停止各有独立结果。Silero 人声确认窗口为 64 ms，参考尾停是 5 个 100 ms 帧加约 150 ms hangover。
- `/api/voice/status` 从 DSP 发布的快照读取声学状态。样例启用 GTCRN，可以按真机的每块处理耗时和识别效果决定是否关闭。 `enc_model_ready` 是模型可用性，`enc_model_loaded` 是已加载状态，`enc_active` 表示已加载且启用，ENC 实际计算只在本机命令采集阶段发生。

#### 3.4.1 声学参数对照

用 [FLEURS 普通话](https://huggingface.co/datasets/google/fleurs)验证集 60 段录音和 4 个合成声线的 40 段普通话短句，按录音和声线划分开发与保留样本。用 16 kHz 信号合成不同电平、噪声、到达角和房间反射，以应用中的模型和 100 ms 处理块回放。检测时延从测试片段的语音起点计。

| 模块 | 对照结果 |
| --- | --- |
| **AEC** | 在 ThinkSmart View 上用 SpeexDSP 对比 160、224、240、256、320 ms，覆盖直达、混响、30/75/120 ms 参考错位及双讲。240 ms 对比 320 ms 的处理耗时中位数为 12.32 对 15.00 ms/块。12 个分组的稳态回声衰减差为 −0.40 至 +0.89 dB，双讲近端增益约 0.91–0.95。 |
| **本地唤醒** | 默认采用专用流式因果 **MDTC ONNX**（545 KiB，`mdtc-v3-quiet-guard`，随仓库追踪 `backend/models/kws_mdtc_xiaomiao.onnx` 与 `.sha256`，单线程 `onnxruntime` + 宽动态因果 AGC + 预 AGC 滚动能量/5 s 动态底噪信噪比触发门限，固定唤醒词「小喵小喵」，独立默认阈值 `mdtc_threshold=0.55`、5 帧均值平滑；保留与 `sherpa-onnx` 同构 5 接口，未改动采音/AEC/DOA/VAD 链路）。自定义其他唤醒词严格使用 `sherpa-onnx`（独立默认阈值 `sherpa_threshold=0.25`，旧单字段 `kws_threshold` 按引擎语义兼容迁移），缺失匹配模型或拼音时直接停用并输出可恢复诊断，绝不静默沿用「小喵小喵」权重。**历史验证集生产预处理回放（参与过检查点选择，非严格盲测）**：在 142 正 / 242 负未见音色合成验证集上，MDTC v3（`0.55`）命中 **131/142**（近场 29/32、远场 29/32、音乐 30/32、连读 20/22、跨引擎 23/24），近音负例 **6/122**、常见中文负例 **0/90**、噪声负例 **0/30**；30 分钟真机 1×/2×/3× 放大安静底噪压力回放 **0 误触发**（原始神经网络峰值 `0.22–0.28`，叠加能量门限后 1× 安静底噪为 `0.000`）；同批语料 `sherpa-onnx` 在 `0.25` 命中 **57/142**（混用 `0.55` 仅 **2/142**）。6 条真机实录与 40 s 房间负例已参与微调选参，不视作盲测；独立未见真人录音与长时（多小时/24h）误触验收记为待完成，可通过 `tools/kws_train/eval_blind_production.py --mode blind` 执行。 |
| **AGC** | ASR 保留最大增益 16×、噪声地板 0.0006、attack/release 0.65/0.45。将增益上限减到 12×会让保留样本的起点 P90 多 100 ms，升到 20×会增加噪声误检。 |
| **VAD** | 将人声确认时长由 100 ms 调到 64 ms。保留子集上起点 P50 从 300 ms 到 200 ms，P90 从 400 ms 到 300 ms，检出均为 103/104，噪声误检均为 9/36。 |
| **双麦阵列** | 在独立噪声的离轴保留样本上，GCC-PHAT 加入对齐相关性后，普通电平角度误差 P90 从 35.0° 到 8.9°，弱语音从 65.0° 到 35.0°。30 个纯独立噪声样本的非零方向锁定由 7 个降至 0 个。保留 256 点 STFT、相干后滤波最小增益 0.25 和指数 0.6。 |

真机用内置扬声器播放测试语音时，双麦和软件 AEC 持续工作，播放活跃窗口的麦克风处理前后总能量差约 4 dB。该指标包含房间噪声。真人距离测试应按设备摆位、播放音量、说话距离和声线分别记录唤醒命中、误触发及完整转写。

#### 3.4.2 语音交接约束与回归入口

语音链路的关键是交接发生时，采音队列、回复任务和播放各自只有一个所有者。下面的约束同时适用于直接调用 API、本机 Kiosk 和手机控制。

| 交接 | 约束与原因 |
| --- | --- |
| 固定唤醒应答 → 指令采音 | `voice_capture.py` 的队列读取权从提示声阶段顺序交给 ASR 采集，二者从不并行消费。PortAudio 的回调时间沿用现有 AEC 校准，ADC 块结束时间用于判断指令起点。提示声期间继续处理 AEC，跨边界的 PCM 先整块经过 AEC，再把应答期间的样本从送入 VAD 的数据中移除。保留提示声刚结束时已入队的帧。恢复后台读队列或在提示声后清空队列会吞掉用户的头一个音节。 |
| 耗尽或切走扬声器参考 → 唤醒门控 | Monitor 进程存在只代表连接。只有近期参考可读、与本机路由相符且本轮采音得到可用 AEC，才允许在播报及回声尾部用关键词打断。原始麦回退仍可在安静的思考期唤醒，蓝牙输出下可以从界面停止。后端用 `aec_standby` 标识本机扬声器空闲且 monitor 保持连接的状态，设置页据此区分待机与回退。 |
| 捕获释放 → 响应或停止 | `VoiceListener._start_response` 持有唯一任务与降音量租约。捕获类请求交来的 ASR 任务和等待中的 HTTP 结果一并释放。响应启动前取消、客户端断线和显式 stop 都走同一份幂等清理；等待者取消不连带取消清理。恢复音量使用引用计数，清理任务只清自己持有的所有权。 `turn_epoch`、`turn_id` 与可选 `client_turn_id` 在 WS/HTTP 中配对，旧结果或旧 stop 不接管新轮。 |
| 预连 → 云端识别 → 执行 | 预连只用来隐藏握手，VAD 确认后才发预卷及 PCM。首个协议确认前的失效可以冷连一次，此时 PCM 尚未消费；取消直接释放预连。只有服务端确认的最终转写可以执行指令。 |
| 固定识别应答 → 流式 TTS | 一轮使用同一个播放代际。云端 SSE 可以在「我看看」播报期间开始，播放器直到提示声结束才接收 PCM。语音工具修改固定应答词时只生成并保存音频，确认语由该轮 TTS 播报。设置页的一键试听使用独立会话。原始播放器在交付 PCM 前无法启动时，复用同一次请求的数据写临时 WAV。已交付 PCM 后管道断开或超时直接结束并报告失败，避免重播半句。真机流式尾部补 250 ms 静音再关闭管道以减少吞尾字。 |

修改上述边界需跑 `backend/tests/test_realtime_contracts.py` 和 `backend/tests/test_farfield_voice_pipeline.py`，前端轮次与重连跑 `node frontend/scripts/test-voice-turn-state.mjs`。本机模拟可验证帧交接与取消顺序，声学取舍以 ARM64 播放中的实测为准。保留现有的唤醒、AEC、AGC、VAD 和阵列参数，调参时按 §3.4.1 的固定样本与保留集对照。

验收时分别做安静唤醒、音乐播放中唤醒、播报中打断及即刻接话。比较 `capture.prompt_to_capture_ms`、`queue_age_max_ms` 和 `frame_processing_max_ms` 区分提示声交接、排队与本机处理，结合 `first_pcm_queued_ms` 和 `asr_finalize_ms` 区分本地上传准备与 ASR 等待。`tts_playback.first_pcm_ms` 是从发起合成到首段 PCM 的时间，`player_submit_ms` 是首段流式 PCM 写入并通过背压检查的时间，回退时则是准备调用本地 WAV 播放器的时间。确认扬声器实际发声的时间需要声学测量。更换 ENC 或 AEC 参数时固定摆位、距离、参考音量和语料，同时记录漏唤醒、误触发、首音节、尾字、队列丢帧和各阶段耗时。

### 3.5 运行状态与恢复

- **eMMC 写保护与纯内存缓存策略**：`journald` 默认 `Storage=volatile` + `RuntimeMaxUse=16M`（驻留 `/run/log/journal` tmpfs），`uvicorn` 开启 `--no-access-log`，WebKit HTTP 缓存强制落在 `XDG_RUNTIME_DIR` / `/tmp` tmpfs（启动超 48 MB 自动清理），照片缩略图纯内存 LRU 缓存（`Semaphore(2)` 限流），TTS 正常经 `pw-cat` 管道播放，回退文件写入运行时临时目录，`.music_state.json` 改 10 秒防抖合并写入（关机立即落盘）。仅当用户在「设置 → 系统与电源」临时打开 `server.debug_log_to_disk` 时，才向 `backend/logs/debug.log` 写入上限 4 MB 的轮转调试日志。
- **WebKitGTK 6.0 触控单路径激活（`touchTapRecovery.ts` + `gtk-dnd-drag-threshold=24`）**：针对 `ft5x06` 触屏和 GTK4/WebKitGTK 2.52.6 在 `touchend.preventDefault()` 后仍可能于重绘卡顿后补发延迟兼容 `click` 的问题，Kiosk 启动器抬高拖拽阈值至 `24px`，前端在 loopback Linux WebKitGTK 环境下启用单路径 `touchend` 即时触发 + `2500ms`（兼容指针链路到达时自动续延 `+1000ms`）去重抑制 + `40ms` 电容防抖 + 弹出遮罩 `data-ghost-click-guard` 保护。
- ConfigStore、mpv 音乐状态与网易云登录会话共用 `app/utils/fs.py` 的 `flush + fsync + os.replace` 原子替换。配置写入按提交顺序完成，提交后在写锁外带 15s 超时隔离按序通知订阅者。REST 与 WS 共用 `_config_epoch` 和 `_config_revision`，客户端用它们拒绝迟到的旧配置，启动时取得配置后再刷新 HA 与天气。版本元数据只用于传输，不写入 YAML。亮度拖动预览只更新背光，确认后持久化；生产环境默认关闭通配 CORS（仅 `THINKSMART_DEV_CORS=1` 开放本地 Vite 跨域），`/assets` 静态资源附带 `Cache-Control: immutable`。
- mpv 限制 `--demuxer-max-bytes=16MiB --demuxer-max-back-bytes=4MiB` 保护 2 GB 内存；闲置 `stop()` 不额外拉起进程；IPC 断开重建按 writer 身份加锁隔离；连续跳过无音源曲目封顶 12 首。
- 网易云会话由 pyncm 恢复并在断电重启路由器晚就绪时按需懒重试；天气服务命中 10 分钟新鲜内存缓存与 24 小时地理编码缓存；Home Assistant 故障时不覆写既有实体缓存。
- WebSocket 最多连接 32 个客户端，分别使用单写入任务与最多 32 条待发送消息，关机时主动排空关闭。合并同轮收音/思考的增量、`voice_status` 状态切换事件和播放进度。重连用 HTTP 补设备状态，用首个 `voice_sync` 消息同步同一进程的语音状态。WS `ui` 导航仅作用于本机 Kiosk 且切页自动收起全屏黑胶弹层。
- 前端优化适配 Adreno 506 与 2 GB 内存：`HalftoneGlow` 预编码为 SVG Data URI 精灵（1 个节点替代 113 个 `<circle>`）、`VinylDisc` 阴影移至静止外环、进度条统一 `transform: scaleX()`、`SiriAuroraRibbon` 在 `done` 态停帧且着色器去 `pow()`、仅在设置页/网络异常时轮询 `/api/system/info`、息屏暂停时钟重算、移除冗余 `<KeepAlive>` 释放相框解码位图与隐藏设置页 DOM。全站零 CSS `blur()`、`backdrop-filter` 和 `drop-shadow()`。

---

## 4. 前后端接口契约（同源 `http://<host>:8765`）

* **REST 路由**：
  * **系统与硬件**：`GET /api/health`、`GET/PUT/PATCH /api/system/config`（`PATCH` 支持原子局部合并并自动同步所有端与运行时订阅者）、`GET /api/system/info`、`GET/DELETE /api/system/debug-log`（可选 eMMC 调试日志状态与清理）、`POST /api/system/brightness`、`POST /api/system/volume`、`POST /api/system/volume/step`、`POST /api/system/screen/sleep`、`POST /api/system/screen/wake`、`POST /api/system/screen/activity`（本机触控活动）、`GET /api/system/wifi`、`POST /api/system/wifi/connect`、`GET /api/system/bluetooth/devices`、`POST /api/system/bluetooth/scan`、`POST /api/system/bluetooth/connect`、`POST /api/system/bluetooth/disconnect`、`GET /api/system/audio/sinks`、`POST /api/system/audio/output`、`POST /api/system/halt`、`POST /api/system/reboot`
  * **天气**：`GET /api/weather/current`（支持可选 `?city=` 任意城市免费地理编码查询，网络异常时最多保留一小时的上次成功数据并标记 `stale`，前端自动重试）
  * **电子相框相册**：`GET /api/photos`、`POST /api/photos/upload`（前端分批传输，单批最多 40 张、单张原图最多 20 MB；Pillow EXIF 纠偏并缩放至长边 `≤1600px` JPEG 85%；串行校验、原子落盘、去重及 200 张 / 150 MB 总量限制）、`DELETE /api/photos/{photo_id}`、`DELETE /api/photos`、`POST /api/photos/control`（`next` / `prev` / `select`，校验相册状态并恢复屏幕）、`GET /api/photos/file/{filename}?v={mtime_ns}&w={64..800}`（带 `immutable` 缓存头，版本随文件修改时间更新，可选 `?w=` 返回内存 LRU 缓存的轻量化 JPEG 缩略图供设置页相册网格使用）
  * **Home Assistant**：`GET /api/ha/status`、`POST /api/ha/call`
  * **网易云音乐**：`GET /api/music/status`、`GET /api/music/qr/new`、`GET /api/music/qr/check`、`POST /api/music/logout`、`GET /api/music/search`、`GET /api/music/lyric`、`GET /api/music/similar`、`GET /api/music/daily`、`GET /api/music/personal-fm`、`GET /api/music/radar`、`GET /api/music/playlists`、`GET /api/music/playlist/{id}`、`GET /api/music/recommend`、`POST /api/music/play`、`POST /api/music/queue/add`、`POST /api/music/favorite`、`POST /api/music/favorites/import`、`POST /api/music/seek`、`POST /api/music/mode`、`POST /api/music/next`、`POST /api/music/prev`、`POST /api/music/toggle`、`POST /api/music/stop`
  * **语音与 TTS**：`GET /api/voice/status`、`GET /api/voice/tools`、`GET /api/voice/capabilities`、`POST /api/voice/command`、`POST /api/voice/listen/start`、`POST /api/voice/listen/stop`、`POST /api/voice/audio`、`POST /api/voice/wake-ack/regenerate`、`POST /api/voice/asr-ack/regenerate`
  * `POST /api/system/brightness` 接收 `{ "percent": 40, "preview": true }`。`preview` 默认 `false`，开启时只即时预览，拖动结束后提交普通请求保存。关机和重启接口报告系统是否受理请求。语音、Wi-Fi 连接、音频切换及音乐播放请求在前端使用各自的等待上限。
* **WebSocket 广播事件（`/ws`，局域网非本机启用 `lan_pin` 时支持 `/ws?pin=<PIN>`，未鉴权连接自动对 `config` 中的密钥与 PIN 脱敏）**：
  * `voice` 包含阶段、文本、回复、操作结果及轮次身份。后端进程生成 `turn_epoch`，实际接受的语音轮次含单调 `turn_id`，本地请求可传 `client_turn_id` 用于首帧前关联和撤销。停止与 HTTP 回包沿用身份，前端忽略旧轮、已关闭轮次和同轮倒退事件。
  * `voice_status` 在常驻唤醒进入切换（`starting`）、监听就绪（`running`）、失败（`error`）或停用（`stopped`）时推送最新 `/api/voice/status` 快照（合并覆盖），驱动设置页与待机提示收敛，避免将配置态误展示为活跃运行态。
  * `voice_sync` 随新连接发送，包含当前语音状态或空闲状态，以及进程 epoch。尚未绑定服务端轮次的本地请求忽略其他轮次的历史完成和空闲快照。结果因保留时间到期转为空闲时，快照包含原轮次及 `result_expired`，同轮次的固定回复继续显示。
  * `music`：`{"is_playing", "track", "position", "duration", "queue", "queue_index", "stream_url", ...}`
  * `screen`：`{"screen_on", "brightness"}`
  * `volume`：`{"volume", "muted"}`（物理音量键与设置页同步触发顶部 Apple 风格音量胶囊 HUD）
  * `config`：完整最新 `AppConfig`
  * `ui`：`{"tab", "settings_section", "vinyl_open"}`（语音控制界面导航）
  * `photos`：`{"photos", "count", "total_bytes", "max_photos", "max_total_bytes"}`（相册增删后全端实时同步）
  * `photo_control`：`{"action": "next|prev|select", "photo_id"}`（语音或手机远程切图控制，由相册 Store 保留当前照片，真机切换至待机相框，即使相框组件暂时未挂载也能接收选图指令；息屏暂停轮播）

---

## 5. 当前交接进度与后续待办

| 阶段 | 状态 | 内容摘要 |
| :--- | :---: | :--- |
| **M1 — 底座与 Apple 风横屏 UI** | ✅ 已完成 | Vue 3 + FastAPI 同源托管、Apple 风格双主题、9 分栏独立设置页、Open-Meteo 天气与常用城市即时切换、WebSocket 同步。 |
| **M2 — 网易云与智能家居闭环** | ✅ 已完成 | 网易云主界面 + 全屏黑胶唱盘与同步歌词、矢量二维码登录与会话持久化、蓝牙音箱/音频输出 API 与 UI、HA 桥接。 |
| **M3 — 全语音闭环与元数据 SSOT** | ✅ 已完成 | 专用流式 MDTC ONNX 本地唤醒「小喵小喵」（545 KB，支持回退 `sherpa-onnx` 自定义词）、固定应答「我在哦」+ 沉默「叮」提示音、阿里云百炼业务空间双协议流式 ASR（`fun-asr-realtime` & `qwen3-asr-flash-realtime`）、百炼 `qwen3-tts-flash` SSE 流式 TTS、`voice_capabilities.yaml` 驱动语音工具与本地快捷规则。 |
| **M4 — ThinkSmart View 真机上机、性能硬化与 24×7 稳定运行** | ✅ 已完成 | 真机已完成 `rickx/ubuntu-thinksmart` 精简部署、1 GB zram + 纯内存 `journald`/tmpfs 零日志写盘、`greetd+sway+WebKitGTK 6.0` GPU 渲染与触控单路径防双击、VCNL4200 接近亮屏/自动调光、WirePlumber 0.4 S16LE + 事件驱动 `pactl subscribe` + 单声道 SpeexDSP AEC 与流式 TTS 真机联调验证。 |
