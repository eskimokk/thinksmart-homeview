# ThinkSmart View 轻量级智能桌面 — 系统概要设计文档（交接版）

> **配套文档**：产品功能与交互边界见 `REQUIREMENTS.md`；本地运行与真机部署速查见 `README.md`；语音能力唯一事实源见 `backend/voice_capabilities.yaml`。

---

## 1. 总体架构与技术栈

本项目采用 **Vue 3 SPA + Python FastAPI 同源托管 + `greetd / cage / cog`** 的极简无 Rust 架构：

```text
[设备端 1280×800]  greetd (tty1) ─▶ cage (Wayland) ─▶ cog (WPE WebKit) ─┐
                                                                        ├──▶ http://<host>:8765
[手机/PC 局域网]    任意浏览器（扫码/设置/搜歌） ─────────────────────────┘         │
                                                                                  ▼
                                                                 Python FastAPI 单体后台
                                                        (托管 frontend/dist + REST API + /ws)
                                                                        │
              ┌───────────────────────┬───────────────────────┬─────────┴──────────┐
              ▼                       ▼                       ▼                    ▼
       硬件与网络层             音乐与音频层            语音元数据引擎          外部轻服务
   VCNL4200 (IIO优先)        pyncm + mpv IPC       sherpa-onnx KWS (int8)   Open-Meteo 天气
   背光 / wpctl / nmcli     PipeWire AEC / BT      百炼双协议流式 ASR       Home Assistant (可选)
   bluetoothctl / halt      (Mac 无mpv浏览器回退)   百炼 qwen3-tts-flash     百炼/OpenAI兼容大模型
```

### 1.1 技术栈定稿
| 层级 | 选型 | 职责与选型理由 |
| :--- | :--- | :--- |
| **系统底座** | Ubuntu 24.04 ARM64（主线内核 6.19，`rickx/ubuntu-thinksmart`） | 扬声器、双麦、蓝牙、VCNL4200、双频 Wi-Fi 与 USB 急救网卡全部调通；部署后需卸载 KDE/SDDM 释放 eMMC 空间。 |
| **显示与合成** | `greetd` + `cage` + `cog`（WPE WebKit） | `greetd` 在 `tty1` 自动拉起 `cage` 避免 DRM/KMS 权限问题；`cog` 纯 Wayland 全屏打开 `http://127.0.0.1:8765`，零窗口装饰、零 Rust 编译链。 |
| **前端 UI** | **Vue 3 (`<script setup>`) + TypeScript + Vite + Tailwind CSS v4 + Pinia** | 细粒度响应式对 APQ8053 友好；打包产物 `frontend/dist/` 仅 ~70 kB gzip JS，由 FastAPI 直接同源托管。 |
| **本地后台** | **Python 3.12/3.13 + FastAPI + asyncio + WebSocket** | 监听 `0.0.0.0:8765`（非本机写操作可选 PIN 保护），统一承载静态前端、硬件控制、音乐、天气、HA 与语音 Agent。 |
| **音频总线** | **PipeWire + WirePlumber + BlueZ (`libspa-0.2-bluetooth`)** | 锁定 `S16LE`；本机扬声器走 WebRTC AEC 参考 Sink，蓝牙音箱直连 A2DP 绕过 AEC。 |

---

## 2. 硬件约束、资源预算与刷机交接要点

### 2.1 内存预算（2 GB RAM + 1 GB zram）
| 组件 | 预计常驻内存 | 控制要点 |
| :--- | :--- | :--- |
| Linux 内核 + systemd + PipeWire + BlueZ + WebRTC AEC | ~270 MB | 普通用户 `ubuntu` + `loginctl enable-linger` |
| `greetd` + `cage` + `cog`（WPE WebKit） | ~180–260 MB | 启用 `WEBKIT_DISABLE_DMABUF_RENDERER=1` 防 GPU 卡死，前端避免重度模糊动画 |
| Python FastAPI + `sherpa-onnx` int8 KWS + IIO 轮询 | ~160–210 MB | 单进程 asyncio；KWS 仅 4.7 MB int8 模型 |
| `mpv` 播放进程 | ~30–50 MB | 空闲极低，播放平稳 |
| **合计** | **~0.65–0.79 GB** | 配合 **1 GB zram**，预留 >1 GB 缓冲，不 OOM |

### 2.2 磁盘预算（8 GB eMMC，实际可用 ~7.2 GB）
| 组件 | 预计占用 | 控制要点 |
| :--- | :--- | :--- |
| 精简后的 Ubuntu 24.04（卸载 KDE Plasma/SDDM） | ~2.2–2.6 GB | `apt purge plasma-* kde-* sddm*` + `autoremove --purge` |
| `greetd` + `cage` + `cog` + `mpv` + `bluez` 依赖 | ~0.65 GB | 安装带 `--no-install-recommends` |
| Python `.venv` + `sherpa-onnx` 模型 + `frontend/dist/` | ~0.45 GB | 清理 pip 缓存，仅留 int8 ONNX 模型文件 |
| `journald` 日志与运行临时文件 | ≤ 0.1 GB | `SystemMaxUse=50M`，临时音频放 `/tmp`（tmpfs） |
| **合计 / 剩余可用** | **~3.4–3.8 GB / 剩余 >3.2 GB** | 防止 eMMC 满载触发只读或加速损耗 |

### 2.3 ThinkSmart View（CD-18781Y）真机硬件避坑清单
1. **Bootloader 与刷机**：原厂 `aboot` 锁死（严禁在原厂 fastboot 执行 `fastboot oem unlock-go`），首次刷机或干净重刷统一走高通 **EDL 9008**（`bkerler/edl`）。
2. **Apple Silicon Mac EDL 线材与权限**：
   * 禁止 C-to-C 线直连，必须用 `纯 USB-C 转 USB-A 转接头` + `数据型 USB-A 转 USB-C 线`；
   * macOS「隐私与安全性 → 允许配件连接」设为 **始终**；
   * 进 EDL 手法：`edl printgpt` 挂起等待 → 拔圆口电源**静置 30 秒** → 插 USB → **按紧音量+和音量−** → 插电源 → 看到 `Device detected :)` 后松手；
   * 修改分区前必须保留原厂整盘备份（`stock-full-emmc.bin`）。
3. **5 GHz Wi-Fi 与蓝牙共存**：WCN3680B 支持 2.4/5 GHz 双频 802.11ac；若主线内核看不到国内 5 GHz 高信道（149–165），执行 `sudo iw reg set CN`。连接蓝牙音箱时优先使用 5 GHz Wi-Fi 避免 2.4 GHz 干扰。
4. **安全关机**：设备无物理电源键，插电执行 `poweroff` 会自动重启，必须使用 `sudo systemctl halt`，黑屏后等待 10 秒再拔电。

---

## 3. 核心模块技术设计

### 3.1 硬件控制与权限（`backend/app/services/hardware.py`）
* **VCNL4200 接近亮屏与环境光自动调光**：优先读取内核 IIO 节点（`/sys/bus/iio/devices/iio:device*/in_proximity_raw` 与 `in_illuminance_raw`），避免与内核 `vcnl4000` 驱动发生 I2C `EBUSY` 冲突；无 IIO 时才回退 `smbus2`。环境光自动亮度采用对数映射（20%–100%）+ 8% 死区 + 5 秒冷却，且亮屏与自动调光不写入 `config.yaml`，减少 eMMC 擦写。
* **蓝牙音箱与双模式音频输出**：
  * 通过 `bluetoothctl` 实现扫描、配对、信任、连接与断开；
  * 通过 `pactl` / `wpctl` 列出并切换 PipeWire 默认 Sink，同步调用 `mpv_player.set_audio_device()` 实时切流；
  * **本机扬声器**走 `pipewire/thinksmart_aec_sink`（WebRTC AEC 闭环）；**蓝牙音箱**直连 `pipewire/bluez_output.*.a2dp-sink`（绕过 AEC 防止无线延迟失锁）；蓝牙断开自动回落本机扬声器。
* **系统权限模板**（均已提供在 `deploy/`）：`udev` 背光与 I2C 规则、`sudoers` 仅放行 `systemctl halt/reboot` 免密。

### 3.2 网易云音乐与播放引擎（`netease.py` + `mpv_player.py`）
* **`pyncm` 适配与会话持久化**：因 PyPI 原包下架，`pyproject.toml` 已锁定公开镜像 `zixing131/pyncm`（`1.3.7`）；扫码登录通过 `WeapiCryptoRequest` 实现，使用 `segno` 后端生成离线 SVG 矢量二维码；登录成功后通过 `DumpCurrentSessionAsString()` 持久化至 `backend/.netease_session`（`0600` 权限），重启自动恢复账号、每日推荐与个人歌单。
* **`mpv` 常驻长连接 IPC**：单条 Unix Socket 异步读循环监听 `time-pos`、`duration`、`pause` 与 `end-file`（按 `list`/`single`/`shuffle` 播放模式自动切歌）；IPC 写入与初始化采用无重入锁设计避免死锁；`duck()` / `unduck()` 采用引用计数防嵌套覆盖，确保语音播报结束后精确还原音量。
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
  1. **常驻唤醒与远场声学前端（`voice_listener.py` + `audio_frontend.py`）**：见下方 **3.4 远场双麦声学前端与全双工打断架构**，Linux 真机优先采音 2 声道 `thinksmart_aec_mic`，KWS 与 ASR 分流处理；
  2. **零延迟固定应答**：唤醒命中 → `mpv.duck()` → 浮层弹出 → **先播完本地固定文件 `backend/assets/wake_ack.wav`（「我在哦」）再开麦收音**，杜绝自录回声；
  3. **远场神经 VAD 断句、400ms 预卷按需连云、沉默轻提示与识别后固定应答**：使用 `sherpa-onnx` 内置 **Silero VAD**（模型缺失时自动回退自适应能量 VAD）精准捕捉 5 米远场弱语音；本地维护 **400 ms 预卷缓冲（Pre-roll）**，仅在检测到真实人声后才发起百炼 ASR WebSocket 连接并冲入预卷帧（误唤醒/沉默时零云端连接与零配额消耗，同时不丢首字辅音）；未检测到人声或 ASR 返回为空时，静默收起浮层并轻响 `backend/assets/dismiss_chime.wav`（「叮」）；若未命中本地短路（需请求云端大模型），立刻异步并行播放本地固定 `backend/assets/asr_ack.wav`（「我看看！」）以遮蔽大模型思考延迟，并在播报最终结果前等待其播完避免声音重叠；
  4. **阿里云百炼业务空间双协议流式 ASR（`asr_client.py`）**：
     * 统一解析业务空间专属域名（`{WorkspaceId}.{region}.maas.aliyuncs.com`，留空自动从 `llm_base_url` 提取）；
     * 原生维护两套独立 WebSocket 协议：**`fun-asr-realtime`**（`/api-ws/v1/inference`，抗噪强）与 **`qwen3-asr-flash-realtime`**（`/api-ws/v1/realtime`，中英混说纠错强）；
  5. **无状态意图引擎 + 可打断高保真 TTS（`voice_agent.py` + `tts_service.py`）**：
     * `VoiceListener` 独占音频生命周期（`mpv.duck/unduck`、打断任务句柄与 TTS 播报），`VoiceAgent` 专注无状态意图路由与工具执行，并通过蓝牙/HA 并发 TTL 缓存确保构建 System Prompt 零子进程/网络阻塞；
     * 命中 `fast_path` 零延迟直出；单工具已返回确定性 `spoken` 回复时直接播报（省去冗余二轮 LLM 延迟），查询/多工具意图经二轮大模型生成 ≤40 字纯口语中文；
     * 通过阿里云百炼业务空间专属端点调用 **`qwen3-tts-flash`**（开启 `X-DashScope-SSE: enable` 单次内联返回 24 kHz PCM，自动剥离内层 44 字节流式 `RIFF` 头消除开头爆音）播报，支持播报期毫秒级无竞态 `stop_playback()` 打断与设置页一键重生成 `wake_ack.wav` / `asr_ack.wav`。

### 3.4 远场双麦声学前端与全双工打断架构（ThinkSmart View Linux 真机）

针对 **Lenovo ThinkSmart View（CD-18781Y）** 横屏双数字麦（DMIC1/DMIC2，Linux UCM2 暴露为 2 声道立体声 `FL`/`FR`，间距约 `0.16 m`）与 **3–5 米远场** 交互目标，采用 **「唤醒与定向解耦、唤醒词锁方向、KWS/ASR 分流降噪、全双工关键词打断」** 的四级声学前端架构：

```text
硬件双 DMIC (FL/FR, 48kHz→16kHz, S16LE)
  │
  ▼ ① PipeWire 2ch WebRTC AEC（deploy/pipewire/99-thinksmart-aec.conf）
      • audio.channels = 2, audio.position = [ FL FR ], audio.rate = 48000（保持音乐 48 kHz 高保真与双麦立体声相位）
      • 以 thinksmart_aec_sink（mpv + pw-play TTS）为参考信号，关闭 PipeWire 侧独立 NS/AGC，仅做双通道独立回声消除 + 高通滤波
      • 完整保留两麦之间的到达时间差（TDOA）与幅度/相位一致性
  │
  ▼ ② 单一常驻 2ch 采音流 + 1 秒 2ch 环形缓冲（voice_listener.py + audio_frontend.py）
      ├─▶ [24×7 常驻唤醒路径 · KWS]
      │     • 不经过会冷启动指歪的自适应波束成形、相干后滤波与神经降噪（避免吞掉「你好小刘」首字与待机耗电）
      │     • 仅做极轻远场软限幅 AGC 后送入 sherpa-onnx int8 KWS
      │     • 默认 `dual_channel` 双通道并行 KWS（左/右麦独立 stream，任一命中即唤醒，零侧面梳状抵消盲区）；
      │       也支持配置切换为 `mono`（单通道）或 `broadside`（正前 `(L+R)/2`）
      │
      └─▶ [唤醒命中瞬间 · 唤醒词 DOA 锁定]
            • 立刻从 1 秒 2ch 环形缓冲提取刚说完的「你好小刘」双通道音频
            • 运行 GCC-PHAT（广义互相关相位变换，受限于物理间距窗口 ±mic_distance_m/c）
            • 100% 锁定真实说话人时延 τ（不会被待机时的空调/风扇/电视带偏）
            │
            ▼ ③ [仅唤醒后 3–10 秒收音路径 · 定向双麦阵 + 流式神经 ENC + 神经 VAD]
                • 定向 Delay-and-Sum 波束成形（整数采样对齐 + 频域无损相位旋转 e^{-jωd} + 节流慢速跟踪；手动按钮录音默认正前 0° 防锁噪）
                • 温和频域相干性后滤波（Coherence Post-Filter，抑制室内漫反射与侧向背景噪声）
                • 远场软限幅 AGC（拉升 5 米处微弱人声并防近讲削波）
                • 流式神经 ENC 背景降噪（sherpa-onnx OnlineSpeechDenoiser · GTCRN，~523 KB 模型，
                  ARM64 单核 RTF < 0.1，专杀双麦阵拦不住的 <500 Hz 低频轰鸣与同向非平稳杂音；可配置开关 `enc_enabled`）
                • 神经 VAD 断句（sherpa-onnx Silero VAD，~628 KB 模型，min_silence_duration=0.15s 配合外层 0.8s 计数实现 ~0.95s 灵敏断句）
                • 400 ms 预卷缓冲（见真实人声才连接百炼流式 ASR WebSocket，干净单声道 16 kHz PCM 流实时上云）
```

#### 全双工语音打断状态机（Keyword Barge-in）
* **常驻不间断采音**：音频采集流常驻运行，唤醒/收音/思考/播报切换零设备重开延迟。
* **状态流转**：
  1. `IDLE`：2ch 音频持续写入 1 秒环形缓冲并喂给 KWS；
  2. `LISTENING`（唤醒命中 → 锁定 DOA → 播完 `wake_ack.wav` 后开麦）：暂停 KWS，音频走定向波束 + GTCRN ENC + Silero VAD + 百炼流式 ASR；
  3. `PROCESSING / SPEAKING`（识别完成 → 后台执行 LLM 与播报 TTS）：当 `barge_in_enabled = true` **且当前处于闭合 AEC 链路（Linux `thinksmart_aec_mic` + 非蓝牙输出）** 时，在进入思考与 TTS 播报阶段立即恢复 KWS 监听；在无 AEC 的 Mac 开发机或蓝牙音箱模式下自动抑制播报期自动打断防自唤醒（界面手动按钮随时可打断）；
  4. **触发打断**：若在 `PROCESSING / SPEAKING` 期间 KWS 再次命中「你好小刘」（或用户手动触发收音），立刻执行：
     * `tts_service.stop_playback()`（毫秒级终止当前 `pw-play` / `afplay` 播报子进程）；
     * 取消上一轮尚未完成的 LLM/TTS 异步任务（`task.cancel()`）；
     * 用新一次唤醒词音频重新锁定 DOA 并无缝切入新一轮 `LISTENING`（`mpv` 引用计数 `duck` 保持平稳不反复跳音量）。
* **平台降级与蓝牙边界**：
  * **Mac 开发机（1ch 默认麦 / 无 PipeWire AEC）**：`AudioFrontend` 自动识别单声道并跳过双麦 DOA/波束成形，保留 AGC + GTCRN（模型存在时）+ Silero VAD + 打断机制；
  * **Linux 蓝牙音箱模式**：因蓝牙 A2DP 延迟不可预测绕过 AEC，仍保留双麦阵列 + GTCRN ENC + Silero VAD + `mpv.duck()`。

---

## 4. 前后端接口契约（同源 `http://<host>:8765`）

* **REST 路由**：
  * **系统与硬件**：`GET/PUT/PATCH /api/system/config`（`PATCH` 支持原子局部合并并自动同步所有端与运行时订阅者）、`GET /api/system/info`、`POST /api/system/brightness`、`POST /api/system/volume`、`POST /api/system/screen/sleep`、`POST /api/system/screen/wake`、`GET /api/system/wifi`、`POST /api/system/wifi/connect`、`GET /api/system/bluetooth/devices`、`POST /api/system/bluetooth/scan`、`POST /api/system/bluetooth/connect`、`POST /api/system/bluetooth/disconnect`、`GET /api/system/audio/sinks`、`POST /api/system/audio/output`、`POST /api/system/halt`、`POST /api/system/reboot`
  * **天气**：`GET /api/weather/current`（支持可选 `?city=` 任意城市免费地理编码查询）
  * **Home Assistant**：`GET /api/ha/status`、`POST /api/ha/call`
  * **网易云音乐**：`GET /api/music/status`、`GET /api/music/qr/new`、`GET /api/music/qr/check`、`POST /api/music/logout`、`GET /api/music/search`、`GET /api/music/lyric`、`GET /api/music/similar`、`GET /api/music/daily`、`GET /api/music/playlists`、`GET /api/music/playlist/{id}`、`GET /api/music/recommend`、`POST /api/music/play`、`POST /api/music/queue/add`、`POST /api/music/seek`、`POST /api/music/mode`、`POST /api/music/next`、`POST /api/music/prev`、`POST /api/music/toggle`、`POST /api/music/stop`
  * **语音与 TTS**：`GET /api/voice/status`、`GET /api/voice/tools`、`GET /api/voice/capabilities`、`POST /api/voice/command`、`POST /api/voice/listen/start`、`POST /api/voice/listen/stop`、`POST /api/voice/audio`、`POST /api/voice/wake-ack/regenerate`、`POST /api/voice/asr-ack/regenerate`
* **WebSocket 广播事件（`/ws`，局域网非本机启用 `lan_pin` 时支持 `/ws?pin=<PIN>`，未鉴权连接自动对 `config` 中的密钥与 PIN 脱敏）**：
  * `voice`：`{"state": "idle|listening|thinking|done", "text", "reply", "actions"}`
  * `music`：`{"is_playing", "track", "position", "duration", "queue", "queue_index", "stream_url", ...}`
  * `screen`：`{"screen_on", "brightness"}`
  * `config`：完整最新 `AppConfig`
  * `ui`：`{"tab", "settings_section", "vinyl_open"}`（语音控制界面导航）

---

## 5. 当前交接进度与后续待办

| 阶段 | 状态 | 内容摘要 |
| :--- | :---: | :--- |
| **M1 — 底座与 Apple 风横屏 UI** | ✅ 已完成 | Vue 3 + FastAPI 同源托管、Apple 风格双主题、8 分栏独立设置页、Open-Meteo 天气与常用城市即时切换、WebSocket 同步。 |
| **M2 — 网易云与智能家居闭环** | ✅ 已完成 | 网易云主界面 + 全屏黑胶唱盘与同步歌词、矢量二维码登录与会话持久化、蓝牙音箱/音频输出 API 与 UI、HA 桥接。 |
| **M3 — 全语音闭环与元数据 SSOT** | ✅ 已完成 | `sherpa-onnx` 本地唤醒「你好小刘」、固定应答「我在哦」+ 沉默「叮」提示音、阿里云百炼业务空间双协议流式 ASR（`fun-asr-realtime` & `qwen3-asr-flash-realtime`）、百炼 `qwen3-tts-flash` SSE 无爆音 TTS、`voice_capabilities.yaml` 21 项元数据驱动。 |
| **M4 — ThinkSmart View 真机上机与调优** | ⏳ 待执行 | 真机获取 SSH（清理旧系统或干净重刷 `rickx/ubuntu-thinksmart`）→ 卸载 KDE 释放 eMMC + 开 1 GB zram → 部署 `deploy/` 模板 → 跑 `m0-smoke-test.sh` 验证 `greetd+cage+cog`、IIO VCNL4200、PipeWire AEC 消回声、蓝牙音箱与 24 小时稳定性。 |
