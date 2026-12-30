<div align="center">

# ThinkSmart HomeView

**把闲置的 Lenovo ThinkSmart View（CD-18781Y）重塑为 Apple 风格极简个人智能桌面终端**

[![Hardware](https://img.shields.io/badge/Hardware-Lenovo_ThinkSmart_View_(CD--18781Y)-1f2937?style=flat-square)](./DESIGN.md)
[![OS](https://img.shields.io/badge/OS-Ubuntu_24.04_ARM64-E95420?style=flat-square&logo=ubuntu&logoColor=white)](./DEPLOY.md)
[![Frontend](https://img.shields.io/badge/Frontend-Vue_3_%2B_Tailwind_v4-4FC08D?style=flat-square&logo=vue.js&logoColor=white)](./frontend/package.json)
[![Backend](https://img.shields.io/badge/Backend-FastAPI_%2B_Python_3.12%2F3.13-009688?style=flat-square&logo=fastapi&logoColor=white)](./backend/pyproject.toml)
[![Voice](https://img.shields.io/badge/Voice-sherpa--onnx_%2B_Bailian_ASR%2FTTS-fa2d48?style=flat-square)](./backend/voice_capabilities.yaml)
[![License](https://img.shields.io/badge/License-MIT-blue?style=flat-square)](./LICENSE)

<p>
  <a href="#核心亮点">核心亮点</a> •
  <a href="#界面预览">界面预览</a> •
  <a href="#真机资源与性能实测">性能实测</a> •
  <a href="#系统架构与语音链路">系统架构</a> •
  <a href="#快速开始">快速开始</a> •
  <a href="#ai-agent-自动部署指引">Agent 自动部署</a> •
  <a href="#真机部署">真机部署</a> •
  <a href="#文档导航与维护约定">文档导航</a>
</p>

<img src="./docs/assets/hero-thinksmart-desk.jpg" alt="ThinkSmart HomeView 真机桌面效果" width="100%" />

</div>

---

## 为什么做这个项目？

**Lenovo ThinkSmart View（CD-18781Y）** 拥有 8 英寸 `1280×800` IPS 触控屏、10W 扬声器、双数字麦克风阵列、红外接近/环境光传感器与双频 Wi-Fi + 蓝牙，在二手市场性价比极高；但它仅配备 **2 GB RAM / 8 GB eMMC**，原厂 Teams 系统已停服，刷入完整 Android 或 KDE/GNOME 桌面又会卡顿且撑爆存储。

**ThinkSmart HomeView** 专为这块硬件从零裁剪打造：抛弃重型桌面环境、Electron 与 Rust 壳，采用 **`greetd` + `sway` + `WebKitGTK 6.0` + Vue 3 SPA + Python FastAPI** 的极简同源架构，在 2 GB 内存上实现了 **Apple Music / macOS 质感**的流畅横屏体验，集成了**网易云音乐（全屏黑胶唱盘与同步歌词）**、**远场双麦语音助手**、**电子相框**、**走近自动亮屏**与**Home Assistant 控制**。

---

## 核心亮点

* **Apple 风格 `1280×800` 光学液态玻璃（Optical Liquid Glass）界面与双主题**：
  * 左侧悬浮四入口直达导轨（**时钟 / 相框 / 音乐 / 设置**）、顶置天气 + 巨型时钟居中排版、底部液态玻璃播放胶囊与 WebGL/2D 双轨 Siri 极光唤醒浮层；全站零 CSS `blur()` / `backdrop-filter` / `drop-shadow()`，面向 Adreno 506 与 2 GB RAM 深度优化。
  * **专辑封面动态氛围光**（默认）与**日夜自动切换**一键/定时切换；手机浏览器同局域网打开同一地址即可辅助输入、传图与遥控。
* **完整网易云音乐体验 + 蓝牙音箱双模式**：
  * 矢量二维码扫码登录与本地会话持久化，支持每日推荐、私人 FM、雷达歌单、红心收藏（全端同步）、列表/单曲/随机洗牌队列与自动跳过无音源曲目。
  * 沉浸式**全屏旋转黑胶唱盘与同步滚动歌词**（支持点击歌词跳转进度）；真机基于 `mpv` 常驻 IPC 播放（限额 16 MiB 缓冲），支持语音唤醒自动压低音量（Audio Ducking）及一键/语音切换**本机扬声器 / 蓝牙 A2DP 音箱**。
* **远场双麦语音助手 & 元数据唯一事实源（SSOT）**：
  * 常驻轻量专用流式因果 **MDTC ONNX 中文唤醒模型**（仅 **545 KB**，默认固定唤醒词 **「小喵小喵」**，内置宽动态因果 AGC 适配 3–5 米远场弱语音；自定义其他词时自动回退 `sherpa-onnx`），叠加单声道 SpeexDSP 软件回声消除（AEC）、512 点分帧 GCC-PHAT 波束成形、可选 GTCRN 降噪与 Silero VAD；唤醒并行预连百炼 ASR，并经 `pw-cat` SSE 管道流式播报 `qwen3-tts-flash` 回复。
  * 全站所有语音能力与快捷规则统一声明在 [`backend/voice_capabilities.yaml`](./backend/voice_capabilities.yaml)（26 项能力）。
* **面向 8 GB eMMC 的零日志写盘与纯内存缓存设计**：
  * 系统 `journald` 默认 `Storage=volatile`（纯内存 16 MB）、`uvicorn --no-access-log`、`/tmp` 挂载 `192 MB tmpfs`，WebKit HTTP 缓存、相册缩略图、流式 TTS 音频及运行态缓存全部驻留内存或 `tmpfs`，音乐播放状态采用 10 秒防抖合并写盘；需要排查故障时可在「设置 → 系统与电源」临时开启**调试日志写入本地存储**（上限 4 MB 轮转，默认关闭，支持一键清空）。
* **待机时钟、电子相框与 VCNL4200 无感亮屏**：
  * 超大等宽数字时钟、免费免 Key 的 Open-Meteo 实时天气、可选右侧纤细 Home Assistant 快捷侧边条（未配置时完全隐藏保持极简）；支持一键或语音切入全屏**电子相框模式**（手机局域网批量上传，自动 EXIF 纠偏与压缩限额保护 eMMC）。
  * 原生驱动 **VCNL4200** 红外接近与环境光传感器：支持走近亮屏、随环境光调亮度、空闲息屏或定时开关屏。息屏叠加 `SleepShield` 防误触遮罩。
* **真机深度硬化与国内零 GitHub 部署**：
  * 内置 1 GB `zram`、`192 MB tmpfs /tmp`、`Storage=volatile` 纯内存 `journald`（16 MB）、WirePlumber `<90` 优先级 `S16LE` 锁定、QCA9379 `CN` 5 GHz 监管域与 90s Wi-Fi 看门狗自愈、安全 `systemctl halt` 关机，以及完整的国内零 GitHub 离线部署手册。

---

## 界面预览

以下六张截图采自当前构建在 1280×800 视口的实际界面，使用示例相册、音乐资料和天气数据。

<table>
  <tr>
    <td width="50%">
      <img src="./docs/assets/screen-standby.png" alt="极简待机桌面" />
      <p align="center"><sub><b>待机桌面（氛围光主题）</b> · 超大居中时钟、Open-Meteo 天气与底部迷你黑胶条（启用 HA 时右侧显示纤细快捷条）</sub></p>
    </td>
    <td width="50%">
      <img src="./docs/assets/screen-photo-frame.png" alt="待机电子相框模式" />
      <p align="center"><sub><b>待机电子相框</b> · 全屏铺满轮播、导轨自动淡隐、首次轻触唤出控件，支持手机批量传图</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="./docs/assets/screen-music.png" alt="网易云音乐发现页" />
      <p align="center"><sub><b>网易云音乐</b> · 扫码登录、每日推荐 / 心动模式 / 私人漫游 / 推荐歌单与底部常驻播放栏</sub></p>
    </td>
    <td width="50%">
      <img src="./docs/assets/screen-vinyl.png" alt="全屏沉浸黑胶唱盘与同步歌词" />
      <p align="center"><sub><b>全屏黑胶唱盘 & 同步歌词</b> · 旋转唱盘、落针动画、点击歌词跳转与播放队列切换</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="./docs/assets/screen-voice.png" alt="双麦语音助手交互浮层" />
      <p align="center"><sub><b>双麦远场语音助手</b> · 顶部液态极光、转写和结果芯片，手动点麦与关键词唤醒共用同一胶囊</sub></p>
    </td>
    <td width="50%">
      <img src="./docs/assets/screen-settings.png" alt="9 分栏系统设置中心" />
      <p align="center"><sub><b>9 分栏设置中心</b> · 外观/相框/Wi-Fi 软键盘/蓝牙/网易云/天气/HA/语音前端一站式配置</sub></p>
    </td>
  </tr>
</table>

---

## 真机资源与性能实测

资源和切页数据来自早期 **Lenovo ThinkSmart View（APQ8053 8×A53 / 2 GB RAM / 8 GB eMMC / Ubuntu 24.04 ARM64）** 测试。前端体积来自当前开发机构建。

| 维度 | 硬件上限 | 实测表现 | 核心优化手段 |
| :--- | :--- | :--- | :--- |
| **内存占用** | 2 GB RAM | **~1.1 GiB 已用**（保留 **750+ MiB** 余量） | `greetd + sway + WebKitGTK 6.0` + 1 GB `zram` + 单进程 asyncio 后台 |
| **磁盘占用** | 8 GB eMMC（可用 ~7.2 GB） | **3.4–3.8 GB**（剩余 **>3.2 GB**） | 卸载 KDE/SDDM、仅留 int8 ONNX 模型、纯内存 `journald`（`Storage=volatile`）、`192M tmpfs /tmp` |
| **界面流畅度** | Adreno 506 GPU | 三页切页 **P50 124 ms**（vs Cairo 199 ms），108 次压测 **0 GPU Fault** | GTK4 NGL、WebKitGTK 加速合成与软件回退 |
| **前端产物体积** | 轻量 SPA | **约 110 kB JS + 15 kB CSS（gzip）** | 主屏按首次进入挂载并保留组件实例，列表缓存有上限 |

---

## 系统架构与语音链路

### 总体架构

```mermaid
flowchart LR
    subgraph Display["展示与操控端"]
        Kiosk["ThinkSmart View 1280×800<br/>greetd → sway → WebKitGTK 6.0"]
        Phone["手机 / PC 局域网浏览器<br/>配置 · 扫码 · 传图 · 搜歌"]
    end

    subgraph Backend["Python FastAPI 单体后台 (:8765)"]
        API["REST API + /ws 独立出站队列与语音快照 + SPA 托管"]
        HW["硬件与网络层<br/>VCNL4200 · 背光 · nmcli · bluetoothctl · halt"]
        Audio["音乐与音频层<br/>pyncm · mpv IPC · PipeWire S16LE / A2DP"]
        Voice["语音元数据引擎<br/>voice_capabilities.yaml 校验与热加载 (25 项能力)"]
        Ext["外部轻服务<br/>Open-Meteo 天气 · Home Assistant (可选)"]
    end

    Kiosk --> API
    Phone --> API
    API --> HW
    API --> Audio
    API --> Voice
    API --> Ext
```

### 远场双麦语音闭环

本机采音、云端识别和播放有各自的交接边界。架构、失败处理和回归入口见 [语音交接约束与回归入口](./DESIGN.md#342-语音交接约束与回归入口)。

```mermaid
flowchart LR
    Mic["独占 PipeWire 双麦采集"] --> AEC["内置扬声器参考 → 可选软件 AEC"]
    AEC --> KWS["本地 KWS / 手动本机录音"]
    KWS -->|"关键词亮屏、按采音时间交接应答与指令"| DSP["GCC-PHAT 定向 → 波束成形、AGC、可选 ENC → VAD"]
    KWS -.->|"原始 WebSocket 预建连"| ASR
    DSP -->|"静默"| Dismiss["轻响提示并退出"]
    DSP -->|"确认人声，发送预卷与实时 PCM"| ASR["百炼流式 ASR"]
    Browser["浏览器麦克风（安全上下文）→ 抗混叠 16 kHz WAV"] --> ASR
    ASR -->|"服务端确认最终转写"| Router{"本地快捷规则"}
    Router -->|"命中"| ExecFast["校验参数并执行"]
    Router -->|"未命中"| LLM["可并行播「我看看」<br/>LLM 工具参数校验与执行"]
    ExecFast --> Reply["界面结果 + 可打断 TTS"]
    LLM --> Reply
```

---

## 语音能力速览

语音工具参数、本地快捷规则和口语示例均以 [`backend/voice_capabilities.yaml`](./backend/voice_capabilities.yaml) 为准。后端执行时按同一份定义校验参数，设置页展示当前可用的工具。

| 场景 | 唤醒后直接说（示例） | 说明 |
| :--- | :--- | :--- |
| **点歌与播控** | “放一首《单车》” / “下一首” / “单曲循环” / “收藏这首歌” | 支持网易云搜歌、切歌、模式切换与红心同步 |
| **桌面与相框** | “打开电子相框” / “下一张照片” / “切回时钟待机” / “打开黑胶唱盘” | 本地快捷处理，联动待机与相框控制 |
| **屏幕与主题** | “亮度调到 50” / “亮一点” / “切换到日夜自动模式” / “每天晚上十一点息屏” | 同步硬件背光、全局主题与定时设置 |
| **音量与蓝牙** | “大声一点” / “切换到蓝牙音箱播放” / “切回本机扬声器” | 自动切换 PipeWire Sink 与 `mpv` 输出流 |
| **天气与家居** | “今天天气怎么样” / “把天气城市改成杭州” / “打开书桌台灯” | Open-Meteo 实时查询 + Home Assistant 联动 |
| **语音与系统** | “开启背景降噪” / “把唤醒应答词改成在呢” / “查一下本机 IP” | 运行时热改声学参数、重生成固定应答音频 |

<details>
<summary>展开查看全部 26 项语音能力模块分布</summary>

* **待机与天气（3 项）**：`weather_get`、`weather_set_city`、`system_get_time`
* **界面与显示（8 项）**：`ui_navigate`、`ui_set_theme_mode`、`ui_set_standby_mode`、`photo_frame_control`、`display_set_brightness`、`display_sleep`、`display_wake`、`display_set_schedule`
* **音频与蓝牙（3 项）**：`audio_set_volume`（含静音/取消静音）、`audio_switch_output`、`audio_list_devices`
* **网易云音乐（7 项）**：`music_play`、`music_toggle_pause`、`music_next`、`music_prev`、`music_stop`、`music_set_play_mode`、`music_set_favorite`
* **智能家居（1 项）**：`ha_call_service`（配置 HA 后自动启用）
* **系统与语音前端（4 项）**：`system_get_info`、`system_set_debug_log`、`voice_set_ack_phrase`、`voice_set_audio_options`

</details>

---

## 快速开始

### AI Agent 自动部署指引

如果你正在使用 AI Coding Agent（Antigravity / Claude Code / Codex / Cursor 等），**无需提前手动 `git clone` 或配置工作目录**——只需先按 [`rickx/ubuntu-thinksmart`](https://github.com/rickx/ubuntu-thinksmart) 指引刷好固件、在初始 KDE 桌面配置好 Wi-Fi 并记下设备 IP（默认 SSH 账号密码为 `ubuntu:thinksmart`），然后在任意空白对话中直接复制下面这段提示词发给 Agent，即可由它自动拉取仓库、在本地完成构建与离线包准备，再推送到 ThinkSmart View 真机并完成验收：

```text
请先拉取仓库 https://github.com/eskimokk/thinksmart-homeview.git 到本地工作目录（如本地已有则更新到最新 main），然后阅读仓库内的 README.md 和 DEPLOY.md，严格按照「AI Agent 自动部署指引」完成本地构建与模型准备，并将 ThinkSmart HomeView 自动部署并验收至我的 ThinkSmart View 真机（SSH：ubuntu@<设备IP>，默认密码 thinksmart，目标目录：/home/ubuntu/thinksmart-desktop）。
```

> **致 AI Agent（For AI Agents）**：当你收到用户从 GitHub 复制的部署提示词时，用户本机可能尚未拉取本仓库。请严格遵循以下流程与安全红线，所有详细命令以仓库内的 [`DEPLOY.md`](./DEPLOY.md) 为唯一操作手册：
>
> 1. **自动拉取仓库并进入工作目录**：
>    * 先检查当前工作目录是否已是 `thinksmart-homeview` 仓库根目录（存在 `backend/pyproject.toml`、`frontend/package.json` 与 `DEPLOY.md`）；
>    * 若不是，则在本地合适目录执行 `git clone https://github.com/eskimokk/thinksmart-homeview.git` 并进入该目录；若本地已存在旧副本且工作区干净，先 `git pull --ff-only` 更新到最新 `main`；
>    * 完整阅读仓库根目录的 `README.md` 与 `DEPLOY.md` 后再执行后续步骤。
> 2. **先确认必要前提（仅在缺失时向用户集中询问一次）**：
>    * 设备已按 [`rickx/ubuntu-thinksmart`](https://github.com/rickx/ubuntu-thinksmart) 的指引刷好固件，并在初始 KDE 桌面中配置好 Wi-Fi、已获取局域网 IP（或已通过 USB 急救网卡 `172.16.42.1` 连通）；
>    * 确认设备 IP 与 SSH 凭据（固件默认账号密码为 `ubuntu:thinksmart`，若用户已修改密码或配置密钥则以用户提供为准；遇到 `known_hosts` 主机指纹变更时，须先向用户核对指纹再更新）；
>    * 若为首次全新部署，是否允许在 Kiosk 验收通过后执行 `purge-kde-safe.sh` 卸载 KDE/SDDM 并执行 `sudo systemctl reboot`；若是增量更新，仅同步变更并重启服务。
> 3. **按“本地开发机预备 → 真机零 GitHub 同步 → 分阶段激活”执行**：
>    * **本地开发机准备（均在仓库根目录执行）**：执行 `npm --prefix frontend install && npm --prefix frontend run build` 构建静态产物；按 `DEPLOY.md` 准备好跨架构纯 Python 离线包 `backend/vendor/pyncm-*.whl`；校验随仓库自带的默认唤醒权重 `backend/models/kws_mdtc_xiaomiao.onnx`（`kws_mdtc_xiaomiao.sha256`）并按需在本地备齐 `gtcrn_simple.onnx` / `silero_vad.onnx`（如需自定义中文唤醒词再按需下载 `sherpa-onnx` 通用模型）。**不要在设备端安装 Node.js、不要在设备端访问 GitHub，也严禁同步 `tools/` 训练目录**。
>    * **真机系统底座（首次部署）**：先检查 `df -h /` 空间，按 `DEPLOY.md` 禁用 KDE Neon `plasmon.sources`、切换国内 `apt` 源、配置 1 GB `zram` 与**纯内存 `journald`**（`Storage=volatile` / `RuntimeMaxUse=16M`，删除 `/var/log/journal`），再安装运行时依赖。
>    * **安全同步至 `/home/ubuntu/thinksmart-desktop/`**：按 `DEPLOY.md` 使用 `rsync`（必须带 `--exclude 'tools/'`）同步源码、`frontend/dist/`、`deploy/`、`backend/vendor/` 与精简 `backend/models/`（增量更新务必保留设备上的 `backend/config.yaml`、`.netease_session`、`.music_state.json`、`photos/`、`.venv/` 与已生成的应答音频，并在设备 `.venv` 补装 `onnxruntime>=1.19.0`）。
>    * **安装依赖与激活 Kiosk**：设备端配置国内 PyPI 镜像，创建 `.venv` 并安装离线 `pyncm` 与 `.[voice,hardware]` + `segno`；依次执行 `bash deploy/scripts/apply-device-config.sh --prepare-only` → `bash deploy/scripts/activate-kiosk.sh`，确认 Sway、Kiosk 窗口、触摸屏与按键全部就绪后再按用户授权执行 `purge-kde-safe.sh` 与冷重启（增量更新执行 `systemctl --user restart thinksmart-backend.service` 与 `sudo systemctl restart greetd`）。
> 4. **硬性安全红线（严禁违反）**：
>    * **严禁**升级/覆盖 `rickx` 定制内核模块或重新启用 `plasmon.sources`（会导致声卡/Wi-Fi 失效或 PipeWire 与 WirePlumber 冲突变 `auto_null`）。
>    * **严禁**单独执行 `pkill thinksmart-kiosk.py`（守护器会误判 GPU 崩溃并降级软件渲染）；刷新前端或重启 Kiosk 必须执行 `sudo systemctl restart greetd`。
>    * **严禁**使用 `poweroff` 关机（无物理电源键，插电会立刻重启），关机必须使用 `sudo systemctl halt`。
>    * **严禁**破坏 8 GB eMMC 零写盘保护：保持 `journald` 为 `Storage=volatile`、后端 `--no-access-log`、默认 `server.debug_log_to_disk: false`，不将运行日志或 WebKit 缓存写回 eMMC。
>    * 如涉及 EDL 9008 刷机，严禁在原厂 fastboot 执行 `fastboot oem unlock-go`，且操作分区前必须先由用户确认保留整盘备份。
> 5. **部署后强制验收（全部实测通过后再向用户汇报）**：
>    * `GET http://127.0.0.1:8765/api/health` 返回 `{"status":"ok","spa_ready":true}`，首页引用的 `assets/index-*.js` / `.css` 与本地最新构建完全一致；
>    * 检查 `thinksmart-kiosk.py` 的 `/proc/<pid>/environ`，确认处于 GPU 渲染模式（`THINKSMART_KIOSK_RENDERER=gpu`、`GSK_RENDERER=ngl`）；
>    * `GET http://127.0.0.1:8765/api/voice/status` 确认 `kws_running=true`、`kws_state="running"`、`active_kws_engine="mdtc-onnx"`、`active_wake_word="小喵小喵"`、`aec_active=true`、`capture_queue_drops=0`；
>    * 确认设备端无 `tools/` 目录、`/var/log/journal` 不存在、`GET /api/system/debug-log` 返回 `enabled: false`、`/tmp` 为 `tmpfs`，并运行 `bash deploy/scripts/m0-smoke-test.sh` 汇报磁盘与内存余量。

---

### 路径 A：本地体验与开发（macOS / Linux，无需真机）

即使手头没有 ThinkSmart View，也可以在电脑上直接运行完整前后端；未安装 `mpv` 时前端会自动切换至浏览器 `<audio>` 回退播放。

#### 1. 准备 Python 后端环境（推荐 Python 3.12 / 3.13，以下步骤均在仓库根目录执行）
```bash
python3.13 -m venv backend/.venv
backend/.venv/bin/pip install -e "./backend[music,voice]"
```

#### 2. 校验默认唤醒权重并下载降噪 / VAD 模型（可选下载自定义词模型）
```bash
mkdir -p backend/models
# 1) 默认固定唤醒词「小喵小喵」专用 MDTC ONNX 模型（~545 KiB，版本 mdtc-v3-quiet-guard）与校验值已随仓库追踪自带，校验完整性：
(cd backend/models && (sha256sum -c kws_mdtc_xiaomiao.sha256 2>/dev/null || shasum -a 256 -c kws_mdtc_xiaomiao.sha256))

#    若需在设置页自定义其他中文唤醒词，再按需下载 sherpa-onnx 通用拼音 KWS 模型（~31 MB）：
# curl -fSL "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2" -o /tmp/kws-model.tar.bz2
# tar -xjf /tmp/kws-model.tar.bz2 -C backend/models && rm -f /tmp/kws-model.tar.bz2

# 2) 流式神经背景降噪模型 GTCRN（~523 KB，5 米远场 ASR 降噪）
curl -fSL "https://github.com/k2-fsa/sherpa-onnx/releases/download/speech-enhancement-models/gtcrn_simple.onnx" -o backend/models/gtcrn_simple.onnx

# 3) 神经语音活动检测模型 Silero VAD（~628 KB，5 米远场精准断句）
curl -fSL "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx" -o backend/models/silero_vad.onnx
```

#### 3. 构建前端并启动同源服务（仍在仓库根目录执行）
```bash
npm --prefix frontend install
npm --prefix frontend run build

backend/.venv/bin/uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8765
```
* 打开浏览器访问 **`http://127.0.0.1:8765/`**（推荐将窗口调整为 `1280×800` 横屏比例），同一局域网手机可访问 `http://<本机IP>:8765/`。
* 前端热更新开发可另开终端执行 `npm --prefix frontend run dev` 并访问 `http://localhost:5173/`（Vite 自动代理 `/api` 与 `/ws` 至 `8765`）。

---

## 真机部署

### 路径 B：ThinkSmart View（CD-18781Y · Ubuntu 24.04 ARM64）

> **强烈建议**：完整分步流程（含 `apt` 清华源、`pyncm` 纯 Python 离线 Wheel 导出、国内零 GitHub 同步部署与排障速查）请直接阅读 **[DEPLOY.md](./DEPLOY.md)**。以下为精简速查：

基于干净的 [`rickx/ubuntu-thinksmart`](https://github.com/rickx/ubuntu-thinksmart) 系统镜像，通过 USB 急救网卡（`ssh ubuntu@172.16.42.1`）或 Wi-Fi SSH 登录设备：

1. **检查 8 GB eMMC 空间并清理缓存**（首次保留原桌面作为恢复入口）：
   ```bash
   sudo apt clean && df -h /
   ```
2. **安装运行时依赖并配置纯内存 `journald`（零日志写盘）**（先按 [DEPLOY.md](./DEPLOY.md) 禁用 KDE Neon `plasmon.sources` 并切国内源；设备端无需安装 `git` 或 Node.js）：
   ```bash
   sudo apt update
   sudo apt install -y --no-install-recommends \
     greetd sway mpv python3-gi gir1.2-gtk-4.0 gir1.2-webkit-6.0 \
     gstreamer1.0-plugins-base gstreamer1.0-plugins-good fonts-noto-cjk \
     pipewire-alsa pipewire-bin pulseaudio-utils libportaudio2 libspeexdsp1 alsa-utils \
     python3-venv rsync bluez libspa-0.2-bluetooth zram-tools
   sudo mkdir -p /etc/systemd/journald.conf.d
   printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=16M\nMaxLevelStore=info\n' | sudo tee /etc/systemd/journald.conf.d/size.conf
   sudo systemctl restart systemd-journald
   sudo rm -rf /var/log/journal 2>/dev/null || true
   ```
3. **零 GitHub 同步代码、前端与离线包**：
   在开发机执行 `npm --prefix frontend run build` 并导出 `backend/vendor/pyncm-*.whl`，连同精简 `backend/models/` 一并 `rsync` 到 `/home/ubuntu/thinksmart-desktop/`；设备端配置清华 PyPI 源后安装离线 `pyncm` 与 `pip install -e ".[voice,hardware]" "segno>=1.6.1"`（完整命令见 [DEPLOY.md](./DEPLOY.md)）。
4. **分阶段应用硬化配置、验证 Kiosk 并冷重启**：
   ```bash
   cd /home/ubuntu/thinksmart-desktop
   bash deploy/scripts/apply-device-config.sh --prepare-only
   bash deploy/scripts/activate-kiosk.sh
   # （可选）确认新桌面正常后，使用带防失联门禁的脚本安全卸载 KDE/SDDM：
   # bash deploy/scripts/purge-kde-safe.sh
   sudo systemctl reboot
   ```
5. **运行真机硬件一键自检**：
   ```bash
   bash deploy/scripts/m0-smoke-test.sh
   ```

---

## 真机硬核避坑精华

部署脚本已自动处理以下 ThinkSmart View 特有硬件坑，深入原理见 [DESIGN.md](./DESIGN.md) 与 [DEPLOY.md](./DEPLOY.md)：

* **Adreno 506 GPU 故障绕行 & WebKitGTK 6.0 触控加固**：默认启用 GTK4 NGL + `FD_MESA_DEBUG=sysmem,noubwc` + WebKit DMA-BUF 合成，叠加 `WEBKIT_SKIA_ENABLE_CPU_RENDERING=1` 避开 `SkiaGPUWorker` 硬件 Fault；内置 35s 心跳检测（GPU 异常先自动重试一次再回退）与 `GL_CONTEXT_LOST` 自愈。Kiosk 将 `gtk-dnd-drag-threshold` 抬至 `24px`，前端 `touchTapRecovery.ts` 实现单路径 `touchend` 即时响应与重绘延迟兼容点击防双击。
* **8 GB eMMC 零日志写盘**：`journald` 设为 `Storage=volatile`（16 MB tmpfs）、`uvicorn --no-access-log`、WebKit 缓存/缩略图/临时音频全驻留内存或 `tmpfs`、`.music_state.json` 10s 防抖落盘；需排查时可在设置页临时开启 4 MB 轮转调试日志。
* **WirePlumber 0.4 音频锁定（优先级 `<90`）**：`55-thinksmart-s16.lua` 早于 `90-enable-all.lua` 强制内置功放与双麦走 `S16LE / 48 kHz / 2ch` 并防功放休眠吞音；`55-thinksmart-bluetooth.lua` 限制蓝牙仅 A2DP，防止 `bluez_input` 劫持内置双麦。后端使用事件驱动 `pactl subscribe` 维护音频路由与 DMIC 增益，通过 `parec --channels=1` + SpeexDSP 单参考软件 AEC 保留原生 HiFi 路径。
* **Wi-Fi 5 GHz 与假死自愈**：持久化 `CN` 监管域（解锁国内 5 GHz 高信道）、关闭 QCA9379 省电、禁用 SSH DSCP/IPQoS 防企业 AP 丢包，并通过 90s 网关保活定时器避免长时间空闲被踢后 `ath10k_sdio` 假死。
* **禁用 KDE Neon 滚动源防声卡变 `auto_null`**：防止 `pipewire` 滚升至 `1.6.x` 与 Ubuntu 24.04 的 `wireplumber 0.4.17` 发生 ABI 冲突。
* **安全关机约定**：设备无物理电源键，插电执行 `poweroff` 会立即重启；必须通过界面安全关机或 `sudo systemctl halt`，黑屏后静候 10 秒再拔电。

---

## 目录结构

<details>
<summary>展开查看完整项目目录结构</summary>

```text
thinksmart-homeview/
├── README.md                              # 项目首页（特性、架构、本地运行与真机部署速查）
├── LICENSE                                # MIT 开源协议
├── DEPLOY.md                              # ThinkSmart View 真机完整部署手册（国内零 GitHub 专版）
├── REQUIREMENTS.md                        # 产品需求文档（PRD）
├── DESIGN.md                              # 系统架构与技术设计文档
├── .agents/rules/project-sync-rules.md    # 文档与语音元数据强制同步工程规范
├── docs/assets/                           # README 真机桌面主图与界面截图
├── backend/                               # Python 3.12/3.13 FastAPI 单体后台
│   ├── pyproject.toml                     # 基础依赖含 NumPy/Pillow，music / voice / hardware 可选组
│   ├── config.example.yaml                # 默认配置模板（首次保存配置时生成 config.yaml）
│   ├── voice_capabilities.yaml            # 语音交互元数据唯一事实源（热加载，26 项能力）
│   ├── models/
│   │   ├── kws_mdtc_xiaomiao.onnx         # 随仓库追踪的默认「小喵小喵」MDTC 唤醒模型（545 KiB，mdtc-v3-quiet-guard）
│   │   └── kws_mdtc_xiaomiao.sha256       # 默认 MDTC 权重 SHA-256 校验文件
│   ├── assets/
│   │   ├── wake_ack.wav                   # 唤醒后零延迟固定应答音频（「我在哦」）
│   │   ├── asr_ack.wav                    # ASR 识别到有效内容后固定应答音频（「我看看！」）
│   │   └── dismiss_chime.wav              # 沉默/误唤醒轻柔结束提示音（「叮」）
│   ├── tests/
│   │   ├── test_farfield_voice_pipeline.py # 远场双麦前端、MDTC/Sherpa KWS 计划、打断状态机与配置迁移单测
│   │   ├── test_realtime_contracts.py     # 实时语音交接、流式 TTS 与播放取消契约测试
│   │   └── test_device_reliability.py     # 硬件、音频路由、状态持久化、Wi-Fi 与部署回归测试
│   └── app/
│       ├── main.py                        # FastAPI 入口、lifespan、/ws 与前端 SPA 同源托管
│       ├── auth.py                        # Loopback 检测与可选局域网 X-ThinkSmart-Pin 鉴权
│       ├── config.py                      # Pydantic 配置模型、磁盘旧配置兼容层、原子 PATCH 与订阅广播
│       ├── http_client.py                 # 全局循环感知的共享 httpx.AsyncClient 连接池
│       ├── ws_hub.py                      # WebSocket 实时事件广播中心（含 voice_status / voice_sync 合并）
│       ├── utils/                         # fs.py（原子写盘）/ process.py（命令与 IP）/ debug_log.py（可选 4 MB 调试日志）
│       ├── routers/                       # system / weather / photos / ha / music / voice 路由
│       └── services/
│           ├── kws_engine.py              # 流式因果 MDTC 唤醒引擎、SHA-256 校验、静默门限与统一 KWS 计划
│           ├── audio_frontend.py          # 双麦远场声学前端（GCC-PHAT/波束/相干后滤波/AGC/GTCRN/Silero VAD）
│           ├── voice_capture.py           # 提示声到指令采音的队列与时间边界
│           ├── echo_cancellation.py       # 独立 parec 扬声器 monitor 订阅与 SpeexDSP 软件 AEC
│           ├── capability_registry.py     # voice_capabilities.yaml 热加载与 Schema/短路编译
│           ├── voice_agent.py             # 无状态元数据语音意图执行器（Function Calling + TTL 上下文缓存）
│           ├── voice_listener.py          # 常驻双麦、1 秒预卷、ASR 会话和打断管理
│           ├── asr_client.py              # 阿里云百炼业务空间双协议流式 ASR（Fun-ASR & Qwen3-ASR）
│           ├── tts_service.py             # 阿里云百炼 qwen3-tts-flash SSE PCM 合成及可取消 WAV 播报
│           ├── netease.py                 # 网易云音乐 pyncm 封装、SVG 二维码与会话持久化
│           ├── mpv_player.py              # mpv 常驻 Unix Socket IPC 与引用计数 Audio Ducking
│           ├── weather_service.py         # Open-Meteo 实时天气与免费城市地理编码
│           ├── photo_service.py           # 电子相框本地相册管理（EXIF 纠偏、缩放压缩、原子落盘与路径隔离）
│           ├── vcnl4200.py                # VCNL4200 芯片校验、PS/ALS 控制与 IIO 兼容
│           ├── hardware.py                # 硬件门面（背光 / VCNL4200 / 安全关机）与服务聚合
│           ├── wifi_service.py            # NetworkManager Wi-Fi 扫描、原子切换回滚与系统级持久化
│           ├── audio_routing.py           # PipeWire 音量、蓝牙 A2DP 音箱路由、双麦与 DMIC 增益守护
│           └── ha_client.py               # 可选 Home Assistant REST 桥接（并发拉取 + TTL 缓存）
├── frontend/                              # Vue 3 + TypeScript + Vite + Tailwind CSS v4 + Pinia
│   ├── package.json / vite.config.ts / tsconfig.json
│   ├── scripts/                           # 5 个前端 Node 回归测试脚本（touch / voice-turn / voice-status-sync / aurora / voice-pcm）
│   └── src/
│       ├── api/client.ts                  # 同源 REST (GET/POST/PATCH/DELETE/Upload) / WS 客户端
│       ├── stores/                        # app.ts（系统底座/WS） / music.ts（播放与歌单） / photos.ts（相框相册）
│       ├── composables/usePlayerControls.ts # 音乐底栏与黑胶页共享进度、模式与时长格式化
│       ├── utils/                         # ambientPalette / browserAudio / coverThumbnail / touchTapRecovery / voicePcm / voiceStatusSync
│       ├── components/                    # AmbientCoverBackdrop / AppleSwitch / HalftoneGlow / NavRail / PhotoFrameCanvas / SiriAuroraRibbon / VinylDisc / VinylPlayerModal / VoiceOverlay / VolumeHud / NetEaseQrPanel / SleepShield / TouchKeyboard
│       │   ├── music/                     # AudioOutputPicker / MusicTrackList / MusicDock 子组件
│       │   └── settings/                  # 9 个 Apple Grouped List 独立设置分栏子组件
│       ├── views/                         # StandbyView / MusicView / SettingsView（增量脏分栏 PATCH 壳层）
│       └── data/musicPreview.ts           # 离线演示曲目与 LRC 歌词解析器
├── tools/kws_train/                       # 本地离线 MDTC 训练、验证回放与独立盲测脚本（部署时通过 --exclude 'tools/' 排除）
└── deploy/                                # ThinkSmart View 真机部署模板（已真机验证）
    ├── greetd/config.toml                 # tty1 自动登录拉起 launch-sway.sh
    ├── sway/config                        # DSI-1 270° 横屏、触控坐标映射与物理音量键联动
    ├── kiosk/launch-sway.sh               # 冷开机等待 /dev/dri/card0
    ├── kiosk/ensure-sway-inputs.sh        # 冷开机核验并补发触摸屏/GPIO 输入设备 udev 事件
    ├── kiosk/launch-kiosk.py              # FD506 GPU 渲染启动、日志限额与软件回退守护
    ├── kiosk/thinksmart-kiosk.py          # GTK4 + WebKitGTK 6.0 全屏 Wayland Kiosk 启动器
    ├── systemd/thinksmart-backend.service # FastAPI 用户级后台服务（等待内置 Source 就绪）
    ├── systemd/tas5782m-preinit.service   # 开机 1s 静音 S16LE 功放预热（消除开机播报 "Left"）
    ├── systemd/thinksmart-wifi-watchdog.* # 每 90s 网关保活 + ath10k_sdio 假死自愈定时器
    ├── systemd/99-thinksmart-timesync.conf# 国内 NTP 源（阿里云/腾讯云）与 Asia/Shanghai 时区同步
    ├── systemd/99-no-coredump.conf        # 禁用 systemd-coredump 防 2 GB RAM / 8 GB eMMC 崩溃转储风暴
    ├── systemd/tmp.mount                  # /tmp 限额 192 MB tmpfs（重启生效，保护 8 GB eMMC 寿命）
    ├── wireplumber/55-thinksmart-s16.lua  # WirePlumber 0.4（优先级 <90）S16LE 锁定与 TAS5782M 防休眠规则
    ├── wireplumber/55-thinksmart-bluetooth.lua # 限制蓝牙为 A2DP 播放，禁止 HFP/bluez_input 劫持内置双麦
    ├── modprobe/99-thinksmart-regdom.conf # 持久化 Wi-Fi CN 监管域（重启后保留 5 GHz 高信道扫描）
    ├── polkit/45-thinksmart-networkmanager.rules # 放行 netdev 组在 Kiosk 无 root 扫描与切换 Wi-Fi
    ├── ssh/99-thinksmart-ipqos.conf       # 关闭 sshd DSCP/IPQoS 标记（防 ath10k/企业 Wi-Fi WMM 丢包）
    ├── network/99-wifi-powersave-off.conf # 关闭 QCA9379 Wi-Fi 节能休眠
    ├── sysctl/99-quiet-console.conf       # 禁止内核日志刷屏覆盖 tty1 Kiosk 画面
    ├── udev/99-thinksmart-hardware.rules  # 背光 video 组与 i2c 权限规则
    ├── sudoers/thinksmart                 # systemctl halt/reboot 与 udevadm trigger 免密白名单
    └── scripts/
        ├── apply-device-config.sh         # 真机系统配置幂等一键应用脚本（含 KWallet Wi-Fi 迁移）
        ├── activate-kiosk.sh              # 安全验证并从原桌面切换到 Sway + WebKitGTK 6.0 Kiosk
        ├── purge-kde-safe.sh              # 卸载 KDE/SDDM 并执行重启前防失联/防黑屏强制门禁校验
        ├── enable-usb-ncm.sh              # 将 USB 急救网卡切为 macOS 原生 CDC ECM/NCM (172.16.42.1)
        ├── wifi-watchdog.sh               # 每 90s 网关保活与 ath10k_sdio 假死自愈探测脚本
        └── m0-smoke-test.sh               # 真机硬件与环境一键自检脚本
```

</details>

---

## 文档导航与维护约定

| 文档 | 用途 |
| :--- | :--- |
| [REQUIREMENTS.md](./REQUIREMENTS.md) | 完整产品需求文档（PRD）、交互边界与模块规范 |
| [DESIGN.md](./DESIGN.md) | 系统架构、内存/磁盘预算、硬件避坑清单与 REST/WS 接口契约 |
| [DEPLOY.md](./DEPLOY.md) | ThinkSmart View 真机完整部署手册（国内零 GitHub 专版） |
| [backend/voice_capabilities.yaml](./backend/voice_capabilities.yaml) | 语音交互能力唯一事实源（25 项能力 Schema 与本地短路规则） |
| [.agents/rules/project-sync-rules.md](./.agents/rules/project-sync-rules.md) | 文档与语音元数据强制同步工程规范 |

> **敏感文件与离线产物不入库**：`backend/config.yaml`（含 API Key / HA Token）、`backend/.netease_session`（网易云登录态）、`backend/models/*`（除随仓库追踪的默认 `kws_mdtc_xiaomiao.onnx` 与 `kws_mdtc_xiaomiao.sha256` 外）、`backend/photos/`、`backend/.music_state.json`、`backend/vendor/` 与 `tools/kws_train/{.venv,data,runs}/` 均已纳入 `.gitignore`；真机部署时严格通过 `--exclude 'tools/'` 防止训练目录上机。

---

## 致谢与免责声明

* **致谢**：本项目在 ThinkSmart View 主线 Linux 驱动、本地语音唤醒与音乐生态方面受益于 [`rickx/ubuntu-thinksmart`](https://github.com/rickx/ubuntu-thinksmart)、[`k2-fsa/sherpa-onnx`](https://github.com/k2-fsa/sherpa-onnx)、[`zixing131/pyncm`](https://github.com/zixing131/pyncm)、[Open-Meteo](https://open-meteo.com/)、`mpv` 与 `sway` 等优秀开源项目与社区。
* **免责声明**：刷机（含 EDL 9008）存在变砖风险，操作前请务必备份原厂整盘镜像；本项目集成的第三方音乐接口仅限个人学习与非商业用途，请尊重版权与平台服务条款。
* **开源协议**：本项目基于 [MIT License](./LICENSE) 开源。
