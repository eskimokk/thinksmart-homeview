# ThinkSmart View 轻量级智能桌面

面向 **Lenovo ThinkSmart View（CD-18781Y，ARM64 / 2 GB RAM / 8 GB eMMC）** 的 Apple 风格极简横屏（`1280×800`）个人智能终端系统，基于 **Vue 3 + Python FastAPI + `greetd / cage / cog`**，内置元数据驱动的双麦语音助手、网易云音乐（含全屏黑胶唱盘与同步歌词）、蓝牙音箱双模式路由与可选 Home Assistant 卡片。

> **项目文档导航**：
> * 产品需求与交互边界：[REQUIREMENTS.md](./REQUIREMENTS.md)
> * 系统架构与技术设计：[DESIGN.md](./DESIGN.md)
> * 语音交互能力唯一事实源：[backend/voice_capabilities.yaml](./backend/voice_capabilities.yaml)
> * 强制同步开发规范：[`.agents/rules/project-sync-rules.md`](./.agents/rules/project-sync-rules.md)

---

## 目录结构

```text
agent/
├── README.md                              # 本项目说明书（本地运行与真机部署）
├── REQUIREMENTS.md                        # 产品需求文档（PRD）
├── DESIGN.md                              # 系统架构与技术设计文档
├── .agents/rules/project-sync-rules.md    # 文档与语音元数据强制同步工程规范
├── backend/                               # Python 3.12/3.13 FastAPI 单体后台
│   ├── pyproject.toml                     # 依赖声明（music / voice / hardware 可选组）
│   ├── config.example.yaml                # 配置文件模板（运行时自动生成 config.yaml）
│   ├── voice_capabilities.yaml            # 语音交互元数据唯一事实源（热加载，21 项能力）
│   ├── assets/
│   │   ├── wake_ack.wav                   # 唤醒后零延迟固定应答音频（「我在哦」）
│   │   ├── asr_ack.wav                    # ASR 识别到有效内容后固定应答音频（「我看看！」）
│   │   └── dismiss_chime.wav              # 沉默/误唤醒轻柔结束提示音（「叮」）
│   ├── tests/
│   │   └── test_farfield_voice_pipeline.py # 远场双麦前端、打断状态机、Pre-roll 与配置同步单测
│   └── app/
│       ├── main.py                        # FastAPI 入口、lifespan、/ws 与前端 SPA 同源托管
│       ├── config.py                      # Pydantic 配置模型、原子 PATCH 合并与订阅广播
│       ├── http_client.py                 # 全局循环感知的共享 httpx.AsyncClient 连接池
│       ├── ws_hub.py                      # WebSocket 实时事件广播中心
│       ├── routers/                       # system / weather / ha / music / voice 路由
│       └── services/
│           ├── audio_frontend.py          # 双麦远场声学前端（GCC-PHAT/波束/相干后滤波/AGC/GTCRN/Silero VAD）
│           ├── capability_registry.py     # voice_capabilities.yaml 热加载与 Schema/短路编译
│           ├── voice_agent.py             # 无状态元数据语音意图执行器（Function Calling + TTL 上下文缓存）
│           ├── voice_listener.py          # 常驻 2ch 采音流、400ms 预卷按需连 ASR 与全双工打断生命周期管理
│           ├── asr_client.py              # 阿里云百炼业务空间双协议流式 ASR（Fun-ASR & Qwen3-ASR）
│           ├── tts_service.py             # 阿里云百炼 qwen3-tts-flash SSE 内联流式 TTS（无竞态毫秒打断）
│           ├── netease.py                 # 网易云音乐 pyncm 封装、SVG 二维码与会话持久化
│           ├── mpv_player.py              # mpv 常驻 Unix Socket IPC 与引用计数 Audio Ducking
│           ├── weather_service.py         # Open-Meteo 实时天气与免费城市地理编码
│           ├── hardware.py                # 背光 / VCNL4200 / Wi-Fi / 蓝牙与音频输出统一协调 / 安全关机
│           └── ha_client.py               # 可选 Home Assistant REST 桥接（并发拉取 + TTL 缓存）
├── frontend/                              # Vue 3 + TypeScript + Vite + Tailwind CSS v4 + Pinia
│   ├── package.json / vite.config.ts / tsconfig.json
│   └── src/
│       ├── api/client.ts                  # 同源 REST (GET/POST/PUT/PATCH/Upload) / WS 客户端
│       ├── stores/app.ts                  # 精简全局状态树、双主题联动与局部配置同步
│       ├── composables/usePlayerControls.ts # 音乐底栏与黑胶页共享进度、模式与时长格式化
│       ├── utils/                         # ambientPalette.ts (封面取色) / browserAudio.ts (<audio> 回退引擎)
│       ├── components/                    # NavRail / VinylDisc / VinylPlayerModal / VoiceOverlay / NetEaseQrPanel / SleepShield / TouchKeyboard
│       │   └── settings/                  # 8 个职责单一的独立设置分栏子组件
│       ├── views/                         # StandbyView / MusicView / SettingsView（增量脏分栏 PATCH 壳层）
│       └── data/musicPreview.ts           # 离线演示曲目与 LRC 歌词解析器
└── deploy/                                # ThinkSmart View 真机部署模板
    ├── greetd/config.toml                 # tty1 自动登录拉起 cage + cog
    ├── systemd/thinksmart-backend.service # FastAPI 用户级后台服务
    ├── pipewire/99-thinksmart-aec.conf    # PipeWire WebRTC AEC（S16LE）模板
    ├── udev/99-thinksmart-hardware.rules  # 背光 video 组与 i2c 权限规则
    ├── sudoers/thinksmart                 # systemctl halt/reboot 免密白名单
    └── scripts/m0-smoke-test.sh           # 真机硬件与环境一键自检脚本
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

基于干净的 `rickx/ubuntu-thinksmart` 系统镜像（通过 USB 急救网卡 `ssh ubuntu@172.16.42.1` 或 Wi-Fi SSH 登录）：

1. **卸载 KDE 释放 8 GB eMMC 空间**：
   ```bash
   sudo systemctl disable --now sddm
   sudo apt purge -y plasma-* kde-* sddm*
   sudo apt autoremove --purge -y && sudo apt clean
   ```
2. **安装运行时依赖、配置 1 GB zram 与日志限额**：
   ```bash
   sudo apt install -y --no-install-recommends greetd cage cog mpv python3-venv zram-tools bluez libspa-0.2-bluetooth
   sudo mkdir -p /etc/systemd/journald.conf.d
   printf '[Journal]\nSystemMaxUse=50M\n' | sudo tee /etc/systemd/journald.conf.d/size.conf
   sudo systemctl restart systemd-journald
   ```
3. **同步项目与前端产物**：将仓库（含已构建的 `frontend/dist/` 与 `backend/models/`）同步到 `/home/ubuntu/thinksmart-desktop/`，并在设备端创建 `backend/.venv` 安装 `pip install -e ".[music,voice,hardware]"`。
4. **应用 `deploy/` 系统配置**：
   * `deploy/udev/99-thinksmart-hardware.rules` → `/etc/udev/rules.d/`，并执行 `sudo usermod -aG video,i2c ubuntu`
   * `deploy/sudoers/thinksmart` → `/etc/sudoers.d/thinksmart`（`sudo chmod 440`）
   * `deploy/pipewire/99-thinksmart-aec.conf` → `~/.config/pipewire/pipewire.conf.d/`，重启 PipeWire 后将 `thinksmart_aec_sink` 设为默认播放设备
   * `deploy/systemd/thinksmart-backend.service` → `~/.config/systemd/user/`，启用 `sudo loginctl enable-linger ubuntu` 并 `systemctl --user enable --now thinksmart-backend.service`
   * `deploy/greetd/config.toml` → `/etc/greetd/config.toml`，执行 `sudo systemctl enable --now greetd`
5. **运行真机硬件自检**：
   ```bash
   bash deploy/scripts/m0-smoke-test.sh
   ```
   *(若 5 GHz Wi-Fi 高信道扫描不到，执行 `sudo iw reg set CN` 后重扫。)*

---

## 维护与交接核心约定

* **语音元数据单一事实源**：任何新增功能、UI 交互或设置项调整，必须同步更新 [backend/voice_capabilities.yaml](./backend/voice_capabilities.yaml) 及 `voice_agent.py` 中同 `id` 的执行分支。
* **敏感文件不入库**：`backend/config.yaml`（含 API Key / HA Token）、`backend/.netease_session`（网易云登录态）与 `backend/models/` 已纳入 `.gitignore`。
