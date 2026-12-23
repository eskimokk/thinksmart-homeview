# ThinkSmart View 轻量级智能桌面

面向 **Lenovo ThinkSmart View（CD-18781Y，ARM64 / 2 GB RAM / 8 GB eMMC）** 的 Apple 风格极简横屏（`1280×800`）个人智能终端系统，基于 **Vue 3 + Python FastAPI + `greetd / sway / WebKitGTK 6.0`**，内置元数据驱动的双麦语音助手、网易云音乐（含全屏黑胶唱盘与同步歌词）、蓝牙音箱双模式路由与可选 Home Assistant 卡片。

> **项目文档导航**：
> * 产品需求与交互边界：[REQUIREMENTS.md](./REQUIREMENTS.md)
> * 系统架构与技术设计：[DESIGN.md](./DESIGN.md)
> * 真机零 GitHub 部署手册：[DEPLOY.md](./DEPLOY.md)
> * 语音交互能力唯一事实源：[backend/voice_capabilities.yaml](./backend/voice_capabilities.yaml)
> * 强制同步开发规范：[`.agents/rules/project-sync-rules.md`](./.agents/rules/project-sync-rules.md)

---

## 目录结构

```text
agent/
├── README.md                              # 本项目说明书（本地运行与真机部署速查）
├── DEPLOY.md                              # ThinkSmart View 真机完整部署手册（国内零 GitHub 专版）
├── REQUIREMENTS.md                        # 产品需求文档（PRD）
├── DESIGN.md                              # 系统架构与技术设计文档
├── .agents/rules/project-sync-rules.md    # 文档与语音元数据强制同步工程规范
├── backend/                               # Python 3.12/3.13 FastAPI 单体后台
│   ├── pyproject.toml                     # 基础依赖含 NumPy，music / voice / hardware 可选组
│   ├── config.example.yaml                # 默认配置模板（首次保存配置时生成 config.yaml）
│   ├── voice_capabilities.yaml            # 语音交互元数据唯一事实源（热加载，24 项能力）
│   ├── assets/
│   │   ├── wake_ack.wav                   # 唤醒后零延迟固定应答音频（「我在哦」）
│   │   ├── asr_ack.wav                    # ASR 识别到有效内容后固定应答音频（「我看看！」）
│   │   └── dismiss_chime.wav              # 沉默/误唤醒轻柔结束提示音（「叮」）
│   ├── tests/
│   │   ├── test_farfield_voice_pipeline.py # 远场双麦前端、打断状态机、Pre-roll 与配置同步单测
│   │   └── test_device_reliability.py     # 硬件、音频路由、状态持久化、Wi-Fi 与部署回归测试
│   └── app/
│       ├── main.py                        # FastAPI 入口、lifespan、/ws 与前端 SPA 同源托管
│       ├── config.py                      # Pydantic 配置模型、原子 PATCH 合并与订阅广播
│       ├── http_client.py                 # 全局循环感知的共享 httpx.AsyncClient 连接池
│       ├── ws_hub.py                      # WebSocket 实时事件广播中心
│       ├── routers/                       # system / weather / photos / ha / music / voice 路由
│       └── services/
│           ├── audio_frontend.py          # 双麦远场声学前端（GCC-PHAT/波束/相干后滤波/AGC/GTCRN/Silero VAD）
│           ├── capability_registry.py     # voice_capabilities.yaml 热加载与 Schema/短路编译
│           ├── voice_agent.py             # 无状态元数据语音意图执行器（Function Calling + TTL 上下文缓存）
│           ├── voice_listener.py          # 常驻 2ch 采音流、800ms 预卷按需连 ASR 与语音取消/打断生命周期管理
│           ├── asr_client.py              # 阿里云百炼业务空间双协议流式 ASR（Fun-ASR & Qwen3-ASR）
│           ├── tts_service.py             # 阿里云百炼 qwen3-tts-flash SSE PCM 合成及可取消 WAV 播报
│           ├── netease.py                 # 网易云音乐 pyncm 封装、SVG 二维码与会话持久化
│           ├── mpv_player.py              # mpv 常驻 Unix Socket IPC 与引用计数 Audio Ducking
│           ├── weather_service.py         # Open-Meteo 实时天气与免费城市地理编码
│           ├── photo_service.py           # 电子相框本地相册管理（EXIF 纠偏、缩放压缩、原子落盘与路径隔离）
│           ├── vcnl4200.py              # VCNL4200 芯片校验、PS/ALS 控制与 IIO 兼容
│           ├── hardware.py                # 硬件门面（背光 / VCNL4200 / 安全关机）与服务聚合
│           ├── wifi_service.py            # NetworkManager Wi-Fi 扫描、原子切换回滚与系统级持久化
│           ├── audio_routing.py           # PipeWire 音量、蓝牙 A2DP 音箱路由、双麦与 DMIC 增益守护
│           └── ha_client.py               # 可选 Home Assistant REST 桥接（并发拉取 + TTL 缓存）
├── frontend/                              # Vue 3 + TypeScript + Vite + Tailwind CSS v4 + Pinia
│   ├── package.json / vite.config.ts / tsconfig.json
│   └── src/
│       ├── api/client.ts                  # 同源 REST (GET/POST/PUT/PATCH/Upload) / WS 客户端
│       ├── stores/                        # app.ts（系统底座/WS） / music.ts（播放与歌单） / photos.ts（相框相册）
│       ├── composables/usePlayerControls.ts # 音乐底栏与黑胶页共享进度、模式与时长格式化
│       ├── utils/                         # ambientPalette.ts (封面取色) / browserAudio.ts (<audio> 回退引擎)
│       ├── components/                    # NavRail / PhotoFrameCanvas / VinylDisc / VinylPlayerModal / VoiceOverlay / VolumeHud / NetEaseQrPanel / SleepShield / TouchKeyboard
│       │   ├── music/                     # MusicSidebar / MusicTrackList / MusicDock 子组件
│       │   └── settings/                  # 9 个职责单一的独立设置分栏子组件
│       ├── views/                         # StandbyView / MusicView / SettingsView（增量脏分栏 PATCH 壳层）
│       └── data/musicPreview.ts           # 离线演示曲目与 LRC 歌词解析器
└── deploy/                                # ThinkSmart View 真机部署模板（已真机验证）
    ├── greetd/config.toml                 # tty1 自动登录拉起 launch-sway.sh
    ├── sway/config                        # DSI-1 270° 横屏、触控坐标映射与物理音量键联动
    ├── kiosk/launch-sway.sh               # 冷开机等待 /dev/dri/card0
    ├── kiosk/launch-kiosk.py              # FD506 GPU 渲染启动与软件回退守护
    ├── kiosk/thinksmart-kiosk.py          # GTK4 + WebKitGTK 6.0 全屏 Wayland Kiosk 启动器
    ├── systemd/thinksmart-backend.service # FastAPI 用户级后台服务（等待内置 Source 就绪）
    ├── systemd/tas5782m-preinit.service   # 开机 1s 静音 S16LE 功放预热（替代上游 Front_Left.wav 防开机播报 "Left"）
    ├── systemd/thinksmart-wifi-watchdog.* # 每 90s 网关保活 + ath10k_sdio 假死自愈定时器
    ├── systemd/99-thinksmart-timesync.conf# 国内 NTP 源（阿里云/腾讯云）与 Asia/Shanghai 时区同步
    ├── systemd/99-no-coredump.conf        # 禁用 systemd-coredump 防 2 GB RAM / 8 GB eMMC 崩溃转储风暴
    ├── systemd/tmp.mount                  # /tmp 限额 192 MB tmpfs（重启生效，保护 8 GB eMMC 寿命）
    ├── wireplumber/55-thinksmart-s16.lua  # WirePlumber 0.4（优先级 <90）S16LE 锁定与 TAS5782M 防休眠规则
    ├── wireplumber/55-thinksmart-bluetooth.lua # 限制蓝牙为 A2DP 播放，禁止 HFP/bluez_input 劫持内置双麦
    ├── modprobe/99-thinksmart-regdom.conf # 持久化 Wi-Fi CN 监管域（重启后保留 5 GHz 高信道扫描）
    ├── polkit/45-thinksmart-networkmanager.rules # 放行 netdev 组在 Kiosk 无 root 扫描与切换 Wi-Fi
    ├── ssh/99-thinksmart-ipqos.conf       # 关闭 sshd DSCP/IPQoS 标记（防止 ath10k/企业 Wi-Fi WMM 丢包卡顿）
    ├── network/99-wifi-powersave-off.conf # 关闭 QCA9379 Wi-Fi 节能休眠（覆盖系统默认配置）
    ├── sysctl/99-quiet-console.conf       # 禁止内核日志刷屏覆盖 tty1 Kiosk 画面
    ├── udev/99-thinksmart-hardware.rules  # 背光 video 组与 i2c 权限规则
    ├── sudoers/thinksmart                 # systemctl halt/reboot 免密白名单
    └── scripts/
        ├── apply-device-config.sh         # 真机系统配置幂等一键应用脚本（含 KWallet Wi-Fi 迁移）
        ├── activate-kiosk.sh              # 安全验证并从原桌面切换到 Sway + WebKitGTK 6.0 Kiosk
        ├── purge-kde-safe.sh              # 卸载 KDE/SDDM 并执行重启前防失联/防黑屏强制门禁校验
        ├── enable-usb-ncm.sh              # 将 USB 急救网卡切为 macOS 原生 CDC ECM/NCM (172.16.42.1)
        └── m0-smoke-test.sh               # 真机硬件与环境一键自检脚本
```

---

## 本地开发与运行（macOS）

### 1. 准备 Python 后端环境（推荐 Python 3.12 / 3.13）
```bash
cd backend
python3.13 -m venv .venv
source .venv/bin/activate
pip install -e ".[music,voice]"
```

### 2. 下载本地语音模型（KWS 唤醒 + 远场 GTCRN ENC 降噪 + Silero VAD）
```bash
mkdir -p backend/models
# 1) 中文唤醒词模型（~31 MB 压缩包，仅需 int8 ONNX）
curl -fSL "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2" -o /tmp/kws-model.tar.bz2
tar -xjf /tmp/kws-model.tar.bz2 -C backend/models
rm -f /tmp/kws-model.tar.bz2

# 2) 流式神经背景降噪模型 GTCRN（~523 KB，5 米远场 ASR 降噪）
curl -fSL "https://github.com/k2-fsa/sherpa-onnx/releases/download/speech-enhancement-models/gtcrn_simple.onnx" -o backend/models/gtcrn_simple.onnx

# 3) 神经语音活动检测模型 Silero VAD（~628 KB，5 米远场精准断句）
curl -fSL "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx" -o backend/models/silero_vad.onnx
```

### 3. 构建前端并启动统一同源服务
```bash
cd frontend
npm install
npm run build
cd ..

backend/.venv/bin/uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8765
```
* 打开浏览器访问 **`http://127.0.0.1:8765/`**（建议使用 `1280×800` 横屏尺寸），手机同局域网可访问 `http://<本机IP>:8765/`。
* 前端热更新开发时，可另开终端运行 `npm --prefix frontend run dev` 并访问 `http://localhost:5173/`（Vite 自动代理 `/api` 与 `/ws` 到 `8765`）。

---

## 真机部署指南（ThinkSmart View · Ubuntu 24.04 ARM64）

> **无 GitHub / 国内网络部署完整步骤**（含 `apt` 清华源、`pyncm` 纯 Python 离线 Wheel 导出与绕过 GitHub 安装、语音模型精简同步与排障）请直接参照 **[DEPLOY.md](./DEPLOY.md)**。以下为精简速查：

基于干净的 `rickx/ubuntu-thinksmart` 系统镜像（通过 USB 急救网卡 `ssh ubuntu@172.16.42.1` 或 Wi-Fi SSH 登录）：

1. **保留原桌面作为恢复入口，检查 8 GB eMMC 剩余空间**：
   ```bash
   sudo apt clean
   df -h /
   ```
2. **安装运行时依赖、配置 1 GB zram 与日志限额**：
   ```bash
   sudo apt update
   sudo apt install -y --no-install-recommends \
     greetd sway mpv python3-gi gir1.2-gtk-4.0 gir1.2-webkit-6.0 \
     gstreamer1.0-plugins-base gstreamer1.0-plugins-good fonts-noto-cjk \
     pipewire-alsa pipewire-bin pulseaudio-utils libportaudio2 alsa-utils \
     python3-venv git rsync bluez libspa-0.2-bluetooth zram-tools
   sudo mkdir -p /etc/systemd/journald.conf.d
   printf '[Journal]\nSystemMaxUse=50M\n' | sudo tee /etc/systemd/journald.conf.d/size.conf
   sudo systemctl restart systemd-journald
   ```
3. **同步项目、前端与离线包（零 GitHub）**：在 Mac 构建 `frontend/dist/` 并从 `.venv` 导出 `backend/vendor/pyncm-*.whl`，连同精简 `backend/models/` 一并 `rsync` 到 `/home/ubuntu/thinksmart-desktop/`；设备端配置清华 PyPI 源后执行 `pip install ./vendor/pyncm-*.whl && pip install -e ".[voice,hardware]" "segno>=1.6.1"`（完整命令见 [DEPLOY.md](./DEPLOY.md)）。
4. **分阶段应用配置，测试 Kiosk 后冷重启**：
   ```bash
   cd /home/ubuntu/thinksmart-desktop
   bash deploy/scripts/apply-device-config.sh --prepare-only
   bash deploy/scripts/activate-kiosk.sh
   sudo systemctl reboot
   ```
   *(脚本自动完成：udev/sudoers 权限、1 GB zram、50 MB journald、禁用 `apport`/coredump 与 KDE `baloo` 崩溃风暴、持久化 Wi-Fi `CN` 监管域与关闭省电、WirePlumber 0.4 `<90` 优先级 `55-thinksmart-s16.lua` 与蓝牙 A2DP-only 规则、清理旧 AEC 与 `99-` 规则、保留 WirePlumber 音频状态、停用上游竞争服务、`sway` 270° 横屏与物理音量键、禁用 `getty@tty1`、`greetd` 与 `thinksmart-backend` 开机自启。)*
5. **运行真机硬件自检**：
   ```bash
   bash deploy/scripts/m0-smoke-test.sh
   ```
   *(若 5 GHz Wi-Fi 高信道扫描不到，执行 `sudo iw reg set CN` 后重扫。)*

---

## 维护与交接核心约定

* **语音元数据单一事实源**：任何新增功能、UI 交互或设置项调整，必须同步更新 [backend/voice_capabilities.yaml](./backend/voice_capabilities.yaml) 及 `voice_agent.py` 中同 `id` 的执行分支。
* **敏感文件与离线缓存不入库**：`backend/config.yaml`（含 API Key / HA Token）、`backend/.netease_session`（网易云登录态）、`backend/models/` 、`backend/.music_state.json` 与 `backend/vendor/` 已纳入 `.gitignore`。
