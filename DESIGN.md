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
| **前端 UI** | **Vue 3 (`<script setup>`) + TypeScript + Vite + Tailwind CSS v4 + Pinia** | 细粒度响应式对 APQ8053 友好；打包产物 `frontend/dist/` 仅 ~70 kB gzip JS，由 FastAPI 直接同源托管。 |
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
| `journald` 日志与运行临时文件 | ≤ 0.1 GB | `SystemMaxUse=50M`，禁用 `apport`/`systemd-coredump` 防止崩溃转储塞满 eMMC 与拖死 2 GB RAM；通过 `deploy/systemd/tmp.mount` 将 `/tmp` 挂载为 `192M` 限额 `tmpfs`（重启生效），`launch-kiosk.py` 自动截断超过 2 MB 的 `/tmp/kiosk.log`，WebKit 缓存目录与 TTS 临时音频均优先写入 `XDG_RUNTIME_DIR`（`/run/user/1000`，`tmpfs`）双保险免写 eMMC |
| **合计 / 剩余可用** | **~3.4–3.8 GB / 剩余 >3.2 GB** | 防止 eMMC 满载触发只读或加速损耗 |

### 2.3 ThinkSmart View（CD-18781Y）真机硬件避坑清单
1. **Bootloader 与刷机**：原厂 `aboot` 锁死（严禁在原厂 fastboot 执行 `fastboot oem unlock-go`），首次刷机或干净重刷统一走高通 **EDL 9008**（`bkerler/edl`）。
2. **Apple Silicon Mac EDL 线材与权限**：
   * 禁止 C-to-C 线直连，必须用 `纯 USB-C 转 USB-A 转接头` + `数据型 USB-A 转 USB-C 线`；
   * macOS「隐私与安全性 → 允许配件连接」设为 **始终**；
   * 进 EDL 手法：`edl printgpt` 挂起等待 → 拔圆口电源**静置 30 秒** → 插 USB → **按紧音量+和音量−** → 插电源 → 看到 `Device detected :)` 后松手；
   * 修改分区前必须保留原厂整盘备份（`stock-full-emmc.bin`）。
3. **Wi-Fi（Qualcomm QCA9379 SDIO / `ath10k_sdio`）、时区与蓝牙共存**：芯片为高通 QCA9379 SDIO（`ath10k_sdio` + `ath10k_core`），支持 2.4/5 GHz 双频；部署脚本通过 `deploy/modprobe/99-thinksmart-regdom.conf`（`options cfg80211 ieee80211_regdom=CN`）+ `iw reg set CN` 持久化中国监管域以确保国内 5 GHz 高信道（149–165）重启后仍可扫描，通过 `deploy/network/99-wifi-powersave-off.conf` 关闭 NetworkManager Wi-Fi 省电，通过 `deploy/systemd/thinksmart-wifi-watchdog.timer`（每 90 秒网关保活，连续 3 次不通且网关邻居无法解析时自动断开重连，避免网关禁用 ICMP 时反复掉线）防止企业 AP 长时间空闲踢出（`Reason 4=DISASSOC_DUE_TO_INACTIVITY`）后 `ath10k_sdio` 触发 `failed to install key -110` 进入假死状态，并通过 `deploy/ssh/99-thinksmart-ipqos.conf`（`IPQoS none`）避免企业 Wi-Fi WMM / `ath10k_sdio` 丢弃 DSCP 标记的 SSH 包；同时通过 `timedatectl set-timezone Asia/Shanghai` 与 `deploy/systemd/99-thinksmart-timesync.conf`（阿里云/腾讯云 NTP）修正 `rickx` 镜像默认的 `Europe/Rome` 时区；优先使用 5 GHz 减少与蓝牙的 2.4 GHz 干扰。注意必须禁用 KDE Neon 滚动源 `plasmon.sources`（防止误将 PipeWire 滚升至 1.6.x 与 `wireplumber 0.4.17` 冲突变成 `auto_null`），且不要随意升级/覆盖 `rickx` 定制内核及树外 `clang-18` KCFI 模块（`snd-soc-tas5782m-dbg.ko`、`ath10k_core.ko`）。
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
* **`mpv` 常驻长连接 IPC**：单条 Unix Socket 异步读循环监听 `time-pos`、`duration`、`pause`、`file-loaded` 与 `end-file`（按 `list`/`single`/`shuffle` 播放模式自动切歌）；确认音源加载后更新当前曲目，加载超时或失败向调用端返回错误；IPC 写入与初始化采用无重入锁设计避免死锁；`duck()` / `unduck()` 采用引用计数防嵌套覆盖，确保语音播报结束后精确还原音量。
* **开发机回退机制**：未安装 `mpv` 时（如 macOS 开发机），`status()` 透出 `stream_url` 与 `mpv_available: false`，前端自动用浏览器 `<audio>` 播放并同步进度与歌词；Linux 真机安装 `mpv` 后自动切回纯 `mpv` 播放。

### 3.3 元数据驱动语音交互架构（SSOT）
本项目最核心的工程规范是 **语音能力单一事实源（`backend/voice_capabilities.yaml`）**：

```text
backend/voice_capabilities.yaml (唯一事实源，修改即热加载)
        │
        ├──▶ CapabilityRegistry.build_tool_schemas()     ──▶ 大模型 Function Calling tools
        ├──▶ CapabilityRegistry.build_capability_summary()──▶ 动态 System Prompt 能力清单
        ├──▶ CapabilityRegistry.match_fast_path()         ──▶ 本地零延迟正则短路路由
        └──▶ GET /api/voice/capabilities                  ──▶ 设置页实时展示全部语音能力
```

* **强制同步规范**（已固化于 `.agents/rules/project-sync-rules.md`）：凡变更需求、UI 或后端控制接口，必须同步更新 `REQUIREMENTS.md` / `DESIGN.md` / `README.md`、`backend/voice_capabilities.yaml` 及 `voice_agent.py` 中同 `id` 的执行分支，并及时清理过时内容。
* **端到端语音闭环**：
  1. **常驻唤醒与远场声学前端（`voice_listener.py` + `audio_frontend.py`）**：见下方 **3.4 远场双麦声学前端与语音会话**，Linux 真机优先通过 PipeWire ALSA 桥采集内置双麦，KWS 与 ASR 分流处理；
  2. **固定应答与屏幕唤醒**：唤醒命中 → `mpv.duck()` → 后端恢复背光并刷新空闲计时 → 浮层弹出 → **先播完本地固定文件 `backend/assets/wake_ack.wav`（「我在哦」）再立即收音**；
  3. **远场神经 VAD 断句、800ms 预卷按需连云、沉默轻提示与识别后固定应答**：使用 `sherpa-onnx` 内置 **Silero VAD**（模型缺失时自动回退自适应能量 VAD）捕捉远场弱语音；本地维护 **800 ms 预卷缓冲（Pre-roll）**，仅在检测到真实人声后才发起百炼 ASR WebSocket 连接并冲入预卷帧（误唤醒/沉默时零云端连接与零配额消耗，同时保留指令起始部分）；未检测到人声或 ASR 返回为空时，静默收起浮层并轻响 `backend/assets/dismiss_chime.wav`（「叮」）；若未命中本地短路（需请求云端大模型），立刻异步并行播放本地固定 `backend/assets/asr_ack.wav`（「我看看！」）以遮蔽大模型思考延迟，并在播报最终结果前等待其播完避免声音重叠；
  4. **阿里云百炼业务空间双协议流式 ASR（`asr_client.py`）**：
     * 统一解析业务空间专属域名（`{WorkspaceId}.{region}.maas.aliyuncs.com`，留空自动从 `llm_base_url` 提取）；
     * 原生维护两套独立 WebSocket 协议：**`fun-asr-realtime`**（`/api-ws/v1/inference`，抗噪强）与 **`qwen3-asr-flash-realtime`**（`/api-ws/v1/realtime`，实时拼接 `text + stash`，中英混说纠错强）；
  5. **无状态意图引擎 + 可打断高保真 TTS（`voice_agent.py` + `tts_service.py`）**：
     * `VoiceListener` 独占音频生命周期（`mpv.duck/unduck`、打断任务句柄与 TTS 播报），`VoiceAgent` 专注无状态意图路由与工具执行，并通过蓝牙/HA 并发 TTL 缓存确保构建 System Prompt 零子进程/网络阻塞；
     * 命中 `fast_path` 零延迟直出；单工具已返回确定性 `spoken` 回复时直接播报（省去冗余二轮 LLM 延迟），查询/多工具意图经二轮大模型生成 ≤40 字纯口语中文；
     * 通过阿里云百炼业务空间专属端点调用 **`qwen3-tts-flash`**（开启 `X-DashScope-SSE: enable` 单次内联返回 24 kHz PCM，自动剥离内层 44 字节流式 `RIFF` 头消除开头爆音）播报，支持播报期毫秒级无竞态 `stop_playback()` 打断与设置页一键重生成 `wake_ack.wav` / `asr_ack.wav`。

### 3.4 远场双麦声学前端与语音会话

真机使用 Rickx 的 UCM2 HiFi 路由和 WirePlumber 0.4，内置扬声器和 DMIC 锁定 S16LE / 48 kHz / 2ch；PipeWire ALSA 桥以 16 kHz 提供采集数据。Rickx 的 UCM 为 TX1/TX2 设置数字增益，设备采音初始化后实测可能回落至 84（0 dB），导致唤醒成功但 VAD 漏检。后端在采音流打开及周期音频刷新时使用 `amixer` 将两个控制恢复至 105（+21 dB，留出近场余量）。PipeWire echo-cancel 模块的虚拟 sink 和 monitor-mode 实验均曾触发 q6asm-dai 故障。后端保留原生双麦采集，以独立 `parec` 读取扬声器 monitor 的 16 kHz 双声道播放参考，通过 SpeexDSP 20 ms 帧、320 ms 自适应滤波进行回声消除。基于采音时间戳与播放样本计数维持参考同步，并使用相关性校正播放延迟；数字静音超过滤波器尾长时直接传递原始采音，节省待机 CPU。处理后的双麦信号送入 KWS 和 ASR，保留空间信息；参考断开、用户关闭 AEC 或切换蓝牙时自动回落原始麦克风，无需重新打开采音设备。

- 待机默认使用左麦单路 KWS（`mono`），可切换双麦独立并行（`dual_channel`）或双麦混合单路（`broadside`）。始终以双声道 1 秒环形缓冲保存音频，命中唤醒词时按实测双麦间距 `70 mm`（`mic_distance_m = 0.07`，16 kHz 下 `max_tau ≈ 3.27` 采样点）在工作线程执行 GCC-PHAT 估计时延，再进行周期平方根汉宁窗（COLA 平坦重建）STFT 波束成形、相干后滤波、软限幅 AGC、GTCRN 和 Silero VAD。3–5 米识别属于真机验证目标。
- 唤醒固定应答播完立刻收音，回声保护不延迟命令采集。ASR 专用 AGC 快速增益提升，使用 800 ms 预卷保留弱语音开头。检测到人声后开启 ASR，整个 ASR 会话最多 35 秒，最后一帧发送后等待最终结果最多 8 秒。取消时清理两个网络方向和采集任务。语音状态包含最近采集的帧数、VAD 命中数与音量诊断。
- 启用且实际连接 AEC 时可在内置扬声器播报期进行关键词打断；原始麦克风回退或蓝牙输出时，播报与回声消退期间清空唤醒缓冲并抑制自动打断，界面手动打断仍有效。语音总开关约束常驻唤醒、手动录音、文字和上传语音入口。
- 语音会话统一管理音乐 duck/unduck；PortAudio 设备打开和关闭在工作线程中执行，避免冷启动声卡协商阻塞 HTTP 事件循环。已聆听期间拒绝重复录音请求，停止录音后不执行已采集的部分指令。固定应答音频生成成功后原子替换并同步配置。
- TTS 通过 SSE 收集 PCM 后播放 WAV，由播放进程代际控制和超时处理打断与回收。

### 3.5 运行状态与恢复

- ConfigStore、mpv 音乐状态与网易云登录会话均采用 `flush + fsync + os.replace` 原子替换防突然断电损坏；TTS 临时音频优先写入 `XDG_RUNTIME_DIR`（`tmpfs`）避免损耗 eMMC。运行亮度、屏幕状态和音量独立于用户配置；前端 WebSocket 重连后刷新完整状态。
- mpv 队列、播放模式、收藏、最近播放、当前曲目和进度持久化至 backend/.music_state.json，重启恢复为暂停，继续播放时重新获取音源。在列表（歌单/每日推荐/收藏/最近/搜索）点歌或「播放全部」时以当前列表替换播放队列并定位至所选曲目；单曲点播插入当前曲目之后；`next_track` / `prev_track` 在列表/随机模式下自动跳过无音源或加载失败曲目，随机模式使用洗牌袋防短时重复并记录历史支持「上一首」回退。
- 网易云会话由 pyncm 恢复，账号状态异步查询；扫码会话独立于当前登录会话。发现页使用每日推荐、私人 FM、雷达歌单、收藏和相似歌曲的真实数据。
- WebSocket 各客户端并发、有界发送；天气、HA 和系统状态定期刷新及按配置事件更新。
- 前端主页面与设置子页按首次进入懒加载并保留实例、表单与滚动状态；音乐发现页、全屏唱盘及一个复用歌曲列表保留，歌单与搜索结果使用最多 12 组、5 分钟 TTL 的内存缓存。账号状态变化时清空音乐列表缓存。相框隐藏或息屏时暂停轮播，二维码退出时停止轮询，相册设置页离开时释放缩略图节点。
- WebKit 使用 `DOCUMENT_BROWSER` 中等资源缓存（缓存目录优先写入 `XDG_RUNTIME_DIR/thinksmart-kiosk-cache` tmpfs）；SPA 入口及 API 数据绕过 HTTP 缓存，未哈希根目录静态文件设 `Cache-Control: no-cache` 强制校验（浏览器麦克风采集通过 `VoiceOverlay.vue` 内联 Blob `AudioWorklet` 实现），Vite 构建文件按内容哈希命名，照片 URL 携带修改时间版本，复用封面和照片资源时仍可正确显示最新内容。
- 氛围模式背景由多点径向渐变与 `AmbientCoverBackdrop` 低分辨率 2D Canvas 多级双线性预柔焦层（`128×80`）叠加实现，零 CSS `filter: blur()`，彻底避免 Adreno 506 / Freedreno `sysmem` 下的高斯模糊分块伪影。

---

## 4. 前后端接口契约（同源 `http://<host>:8765`）

* **REST 路由**：
  * **系统与硬件**：`GET /api/health`、`GET/PUT/PATCH /api/system/config`（`PATCH` 支持原子局部合并并自动同步所有端与运行时订阅者）、`GET /api/system/info`、`POST /api/system/brightness`、`POST /api/system/volume`、`POST /api/system/volume/step`、`POST /api/system/screen/sleep`、`POST /api/system/screen/wake`、`POST /api/system/screen/activity`（本机触控活动）、`GET /api/system/wifi`、`POST /api/system/wifi/connect`、`GET /api/system/bluetooth/devices`、`POST /api/system/bluetooth/scan`、`POST /api/system/bluetooth/connect`、`POST /api/system/bluetooth/disconnect`、`GET /api/system/audio/sinks`、`POST /api/system/audio/output`、`POST /api/system/halt`、`POST /api/system/reboot`
  * **天气**：`GET /api/weather/current`（支持可选 `?city=` 任意城市免费地理编码查询，网络异常时最多保留一小时的上次成功数据并标记 `stale`，前端自动重试）
  * **电子相框相册**：`GET /api/photos`、`POST /api/photos/upload`（前端分批传输，单批最多 40 张、单张原图最多 20 MB；Pillow EXIF 纠偏并缩放至长边 `≤1600px` JPEG 85%；串行校验、原子落盘、去重及 200 张 / 150 MB 总量限制）、`DELETE /api/photos/{photo_id}`、`DELETE /api/photos`、`POST /api/photos/control`（`next` / `prev` / `select`，校验相册状态并恢复屏幕）、`GET /api/photos/file/{filename}?v={mtime_ns}&w={64..800}`（带 `immutable` 缓存头，版本随文件修改时间更新，可选 `?w=` 返回内存 LRU 缓存的轻量化 JPEG 缩略图供设置页相册网格使用）
  * **Home Assistant**：`GET /api/ha/status`、`POST /api/ha/call`
  * **网易云音乐**：`GET /api/music/status`、`GET /api/music/qr/new`、`GET /api/music/qr/check`、`POST /api/music/logout`、`GET /api/music/search`、`GET /api/music/lyric`、`GET /api/music/similar`、`GET /api/music/daily`、`GET /api/music/personal-fm`、`GET /api/music/radar`、`GET /api/music/playlists`、`GET /api/music/playlist/{id}`、`GET /api/music/recommend`、`POST /api/music/play`、`POST /api/music/queue/add`、`POST /api/music/favorite`、`POST /api/music/favorites/import`、`POST /api/music/seek`、`POST /api/music/mode`、`POST /api/music/next`、`POST /api/music/prev`、`POST /api/music/toggle`、`POST /api/music/stop`
  * **语音与 TTS**：`GET /api/voice/status`、`GET /api/voice/tools`、`GET /api/voice/capabilities`、`POST /api/voice/command`、`POST /api/voice/listen/start`、`POST /api/voice/listen/stop`、`POST /api/voice/audio`、`POST /api/voice/wake-ack/regenerate`、`POST /api/voice/asr-ack/regenerate`
* **WebSocket 广播事件（`/ws`，局域网非本机启用 `lan_pin` 时支持 `/ws?pin=<PIN>`，未鉴权连接自动对 `config` 中的密钥与 PIN 脱敏）**：
  * `voice`：`{"state": "idle|listening|thinking|done", "text", "reply", "actions"}`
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
| **M3 — 全语音闭环与元数据 SSOT** | ✅ 已完成 | `sherpa-onnx` 本地唤醒「你好小刘」、固定应答「我在哦」+ 沉默「叮」提示音、阿里云百炼业务空间双协议流式 ASR（`fun-asr-realtime` & `qwen3-asr-flash-realtime`）、百炼 `qwen3-tts-flash` SSE 无爆音 TTS、`voice_capabilities.yaml` 24 项元数据驱动。 |
| **M4 — ThinkSmart View 真机上机与调优** | 🔄 进行中 | 干净刷回 `rickx/ubuntu-thinksmart` → 卸载 KDE 释放 eMMC + 开 1 GB zram → 部署 `deploy/` 模板 → 跑 `m0-smoke-test.sh` 验证 `greetd+sway+WebKitGTK 6.0`、VCNL4200 用户态控制或 IIO、S16LE 双麦音频、蓝牙音箱与 24 小时稳定性。 |
