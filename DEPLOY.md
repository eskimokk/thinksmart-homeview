# ThinkSmart HomeView（ThinkSmart View CD-18781Y）本机部署指南（国内无 GitHub 专版）

本指南面向 **Lenovo ThinkSmart View（APQ8053 ARM64 / 2 GB RAM / 8 GB eMMC / Ubuntu 24.04 ARM64）**，全程按**目标设备无法直连 `github.com`** 的前提设计：

* **设备端零 GitHub 依赖**：不从 GitHub 拉代码、不从 GitHub `pip install`、不从 GitHub 下载模型、设备端甚至不需要安装 `git` 或 `Node.js`。
* **核心策略**：**Mac 端预构建前端 + 导出纯 Python `pyncm` 离线包 + 精简拷贝本地模型**，设备端仅连接 **清华/阿里云国内镜像源**（`apt` + `PyPI`）。

---

## 一、外网依赖与零 GitHub 绕行总览

| 依赖环节 | 原本可能卡住的地址 | 本指南绕行方案 |
| :--- | :--- | :--- |
| 系统软件包（`apt`） | `ports.ubuntu.com`（海外慢） | 切换清华 `ubuntu-ports` 国内源（适配 Ubuntu 24.04 `ubuntu.sources`） |
| 网易云音乐库 `pyncm` | `git+https://github.com/zixing131/pyncm.git` | **Mac 本地打包纯 Python `.whl`（34 KB，`py3-none-any` 跨架构）同步上机**，本地安装，依赖走清华 PyPI |
| 其余 Python 依赖（FastAPI、`sherpa-onnx`、`numpy` 等） | `pypi.org` | `pip` 全局切清华 PyPI 镜像（含全部 ARM64 `aarch64` 预编译 wheel） |
| 语音 ONNX 模型（MDTC KWS / GTCRN / Silero VAD） | `github.com/k2-fsa/sherpa-onnx/releases` | **默认固定词模型 `kws_mdtc_xiaomiao.onnx`（545 KiB，`mdtc-v3-quiet-guard`）与 `.sha256` 随仓库追踪自带**；其余大权重从 Mac 的 `backend/models/` 精简同步（排除 `tools/` 训练树与 25 MB 未用 fp32 权重） |
| 前端 Vue 3 SPA | `npmjs.org` + 设备端编译慢 | **Mac 端 `npm run build` 构建后直接同步 `frontend/dist/`**（当前约 110 kB JS + 15 kB CSS，gzip） |

---

## 二、阶段 0：在 Mac 上准备“零 GitHub 同步包”（约 1 分钟）

在 Mac 项目根目录（`agent/`）下执行以下步骤：

### 1. 构建最新前端产物（设备端免装 Node.js）
```bash
npm --prefix frontend run build
```
确认 `frontend/dist/index.html` 已生成。

### 2. 导出纯 Python `pyncm` 离线 Wheel（Mac 本身不连 GitHub 也能打包）
`pyncm 1.3.7` 是 100% 纯 Python 包（无 C 扩展），在 macOS 上打包的 `py3-none-any.whl` 可直接在 Linux ARM64 上安装。

直接从 Mac 现有的 `backend/.venv` 零联网打包：
```bash
mkdir -p backend/vendor
backend/.venv/bin/python -c "
import pathlib, zipfile
sp = next(pathlib.Path('backend/.venv/lib').glob('python*/site-packages'))
dist = next(sp.glob('pyncm-*.dist-info'))
ver = dist.name.removesuffix('.dist-info').split('-', 1)[1]
out = pathlib.Path(f'backend/vendor/pyncm-{ver}-py3-none-any.whl')
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
    for root in (sp / 'pyncm', dist):
        for f in sorted(root.rglob('*')):
            if f.is_file() and '__pycache__' not in f.parts and f.name not in ('direct_url.json', 'INSTALLER', 'RECORD'):
                zf.write(f, f.relative_to(sp))
    rec = '\n'.join(f'{n},,' for n in zf.namelist()) + f'\n{dist.name}/RECORD,,\n'
    zf.writestr(f'{dist.name}/RECORD', rec)
print('已生成离线包:', out, out.stat().st_size, 'bytes')
"
```
> **备选**（若新 Mac 上未建 `.venv` 但 Mac 有代理可访问 GitHub）：
> ```bash
> pip wheel --no-deps "git+https://github.com/zixing131/pyncm.git" -w backend/vendor
> ```

### 3. 检查本地语音模型齐全与校验值
```bash
ls -lh backend/models/kws_mdtc_xiaomiao.onnx \
       backend/models/kws_mdtc_xiaomiao.sha256 \
       backend/models/gtcrn_simple.onnx \
       backend/models/silero_vad.onnx
(cd backend/models && shasum -a 256 -c kws_mdtc_xiaomiao.sha256)
```
> * 默认固定唤醒词「小喵小喵」权重 `backend/models/kws_mdtc_xiaomiao.onnx`（545 KiB，`mdtc-v3-quiet-guard`）与校验文件 `kws_mdtc_xiaomiao.sha256` 已随仓库追踪，**干净 `git clone` 无需额外下载**。
> * 若某台全新 Mac 上尚未下载降噪/VAD（或自定义词所需的 `sherpa-onnx` 通用唤醒模型）且无法直连 GitHub，可从国内镜像下载后放入 `backend/models/`：
>   * **HuggingFace 国内镜像**：将 `https://huggingface.co/...` 替换为 `https://hf-mirror.com/...` 搜索 `gtcrn_simple.onnx`、`silero_vad.onnx`（自定义唤醒词再按需下载 `csukuangfj/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01`）；
>   * **ModelScope 魔搭**：搜索 `k2-fsa` 官方仓库下载对应 ONNX 模型。

---

## 三、阶段 1：ThinkSmart View 真机清理与国内源配置

通过 USB 急救网卡（`ssh ubuntu@172.16.42.1`）或局域网 Wi-Fi IP 登录 ThinkSmart View：

> 若国内 5 GHz 高信道（149–165）扫不到 Wi-Fi，先执行：`sudo iw reg set CN` 后重新扫描。

### 1. 原版 Plasma 6 硬件基线与磁盘检查

首次切换保留 Plasma 6 / SDDM，先确认 SSH、双麦、扬声器、传感器及背光正常，确保可以恢复原桌面。清理下载缓存并检查根分区空间后再安装新桌面依赖。
```bash
sudo apt clean
df -h /
```
若磁盘空间不足，先清理软件包缓存与无用日志。新版桌面通过完整重启验证后，再评估是否卸载旧桌面释放空间。

### 2. 关闭 KDE Neon 滚动源并切换 Ubuntu 24.04 ARM64 清华国内源
> **重要避坑**：`rickx` 镜像自带 `/etc/apt/sources.list.d/plasmon.sources` 与 `/etc/apt/preferences.d/99-neon.pref`（优先级 900），若直接 `apt install pipewire-alsa` 会从海外 KDE Neon 源把 `pipewire` 单独滚升到 `1.6.0`，与 Ubuntu 24.04 的 `wireplumber 0.4.17` 发生 ABI 冲突（`alsa.lua:200: table index is nil`，声卡直接变 `auto_null` 无声）。必须先禁用 `plasmon.sources` 并删掉 `99-neon.pref`，统一走纯 Ubuntu 24.04 LTS 清华源：

```bash
if [ -f /etc/apt/sources.list.d/plasmon.sources ]; then
  sudo sed -i 's/^Enabled:.*/Enabled: no/' /etc/apt/sources.list.d/plasmon.sources
fi
sudo rm -f /etc/apt/preferences.d/99-neon.pref

if [ -f /etc/apt/sources.list.d/ubuntu.sources ]; then
  sudo cp /etc/apt/sources.list.d/ubuntu.sources /etc/apt/sources.list.d/ubuntu.sources.bak
  sudo sed -i 's|http://ports.ubuntu.com/ubuntu-ports|https://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports|g' /etc/apt/sources.list.d/ubuntu.sources
  sudo sed -i 's|https://ports.ubuntu.com/ubuntu-ports|https://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports|g' /etc/apt/sources.list.d/ubuntu.sources
fi
if [ -f /etc/apt/sources.list ]; then
  sudo cp /etc/apt/sources.list /etc/apt/sources.list.bak
  sudo sed -i 's|http://ports.ubuntu.com/ubuntu-ports|https://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports|g' /etc/apt/sources.list
  sudo sed -i 's|https://ports.ubuntu.com/ubuntu-ports|https://mirrors.tuna.tsinghua.edu.cn/ubuntu-ports|g' /etc/apt/sources.list
fi
sudo apt update
```
*(若清华源临时抖动，可将上述域名替换为 `mirrors.aliyun.com/ubuntu-ports`。若此前已误装 Neon 的 PipeWire 1.6.x 导致 `auto_null`，执行 `sudo apt install --allow-downgrades pipewire=1.0.5-* pipewire-bin=1.0.5-* pipewire-pulse=1.0.5-* pipewire-alsa=1.0.5-* libpipewire-0.3-0t64=1.0.5-* libpipewire-0.3-common=1.0.5-* libpipewire-0.3-modules=1.0.5-* libspa-0.2-modules=1.0.5-* libspa-0.2-bluetooth=1.0.5-*` 回退对齐 LTS 即可。)*

### 3. 安装运行时依赖（无 KDE / 无 Rust / 无 Node.js）
```bash
sudo apt install -y --no-install-recommends \
  greetd sway mpv \
  python3-gi gir1.2-gtk-4.0 gir1.2-webkit-6.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good fonts-noto-cjk \
  pipewire-alsa pipewire-bin pulseaudio-utils libportaudio2 libspeexdsp1 alsa-utils \
  python3-venv rsync bluez libspa-0.2-bluetooth zram-tools
sudo apt clean
```
安装 greetd 前可以用 `sudo systemctl mask --runtime greetd.service` 避免包安装时自动抢占 Plasma；激活脚本会解除临时屏蔽。
* `sway` 替代旧版 `cage`（原生支持 `DSI-1 transform 270` 横屏、触控坐标同步映射与物理音量键绑定）；
* `pipewire-alsa` + `libportaudio2` 为 Linux 下 `sounddevice` 接入 PipeWire 2ch 双麦必需系统库；
* `python3-gi` + `gir1.2-gtk-4.0` + `gir1.2-webkit-6.0` 驱动轻量全屏 Wayland Kiosk（`deploy/kiosk/thinksmart-kiosk.py`）；
* `fonts-noto-cjk` 保障中文字体渲染不出现方块。**注意**：`rickx` 镜像为了压缩体积删除了 `/usr/share/fonts/opentype/noto/` 字体文件但保留了 `dpkg` 已安装记录，若 `fc-list :lang=zh` 为空，必须执行 `sudo apt-get purge -y fonts-noto-cjk-extra && sudo apt-get install -y --reinstall fonts-noto-cjk && sudo fc-cache -fv`（`apply-device-config.sh` 也会自动检测并修复）。

### 4. 配置 1 GB zram、纯内存 `journald`（零日志写盘）并禁用崩溃转储风暴（保护 2 GB RAM & 8 GB eMMC）
> 提前启用 zram/禁转储以防阶段 3 `pip install` OOM；阶段 4 的 `apply-device-config.sh` 会幂等复核。

```bash
# 1) 配置 1 GB zram（与 apply-device-config.sh 一致）
printf 'ALGO=lz4\nSIZE=1024\nPRIORITY=100\n' | sudo tee /etc/default/zramswap
sudo systemctl enable --now zramswap
swapon --show

# 2) 将 systemd 日志改为纯内存/tmpfs（Storage=volatile，上限 16 MB），避免长期写坏 8 GB eMMC
#    需要排查故障时可在 Web「设置 → 系统与电源」临时打开调试日志写盘开关（默认关闭）
sudo mkdir -p /etc/systemd/journald.conf.d /etc/systemd/coredump.conf.d
printf '[Journal]\nStorage=volatile\nRuntimeMaxUse=16M\nMaxLevelStore=info\n' | sudo tee /etc/systemd/journald.conf.d/size.conf
sudo systemctl restart systemd-journald
sudo rm -rf /var/log/journal 2>/dev/null || true

# 3) 禁用 apport / systemd-coredump / KDE baloo（防止 2 GB RAM 上出现崩溃转储 OOM 死亡螺旋）
printf '[Coredump]\nStorage=none\nProcessSizeMax=0\n' | sudo tee /etc/systemd/coredump.conf.d/99-no-coredump.conf
[ -f /etc/default/apport ] && sudo sed -i 's/^enabled=1/enabled=0/' /etc/default/apport
sudo systemctl disable --now apport.service apport-autoreport.path apport-autoreport.timer 2>/dev/null || true
sudo rm -rf /var/lib/systemd/coredump/* /var/crash/*
balooctl6 disable 2>/dev/null || balooctl disable 2>/dev/null || true
```

---

## 四、阶段 2：从 Mac 同步代码、前端、精简模型与 `pyncm` 离线包

**切回 Mac 终端**（仍在项目根目录 `agent/`），将下方 `THINKSMART_IP` 替换为设备实际 IP（USB 急救网为 `172.16.42.1`，或改为局域网 Wi-Fi IP）：

```bash
export THINKSMART_IP=172.16.42.1

# 1. 同步项目源码、预构建前端 frontend/dist、离线包 backend/vendor 与 deploy 模板
#    注意：必须排除 tools/（本地训练虚拟环境、数据集与真机实录不带入 8 GB eMMC）
chmod +x deploy/kiosk/launch-sway.sh deploy/kiosk/launch-kiosk.py deploy/kiosk/thinksmart-kiosk.py
rsync -avz --delay-updates --delete-delay \
  --exclude '.git/' \
  --exclude 'docs/' \
  --exclude 'tools/' \
  --exclude 'backend/.venv/' \
  --exclude 'backend/models/' \
  --exclude 'backend/logs/' \
  --exclude 'backend/photos/' \
  --exclude 'backend/config.yaml' \
  --exclude 'backend/.netease_session' \
  --exclude 'backend/.music_state.json' \
  --exclude 'backend/assets/wake_ack.wav' \
  --exclude 'backend/assets/asr_ack.wav' \
  --exclude 'backend/**/__pycache__/' \
  --exclude 'frontend/node_modules/' \
  --exclude '.DS_Store' \
  ./ ubuntu@${THINKSMART_IP}:/home/ubuntu/thinksmart-desktop/

# 首次部署补齐默认应答音频；更新时保留设备端已生成音频
rsync -av --ignore-existing backend/assets/wake_ack.wav backend/assets/asr_ack.wav ubuntu@${THINKSMART_IP}:/home/ubuntu/thinksmart-desktop/backend/assets/

# 2. 精简同步运行时语音模型（包含 545 KiB 默认 MDTC 权重与 .sha256，跳过未用 fp32 权重与 test_wavs）
rsync -avz \
  --exclude 'test_wavs/' \
  --exclude '*-64.onnx' \
  --exclude 'thinksmart_keywords.txt' \
  --exclude '.DS_Store' \
  ./backend/models/ ubuntu@${THINKSMART_IP}:/home/ubuntu/thinksmart-desktop/backend/models/
```

**可选**：如果想把 Mac 上已经填好百炼 API Key 的 `config.yaml` 和已扫码登录的网易云 `.netease_session` 直接带到真机（避免重新填写/扫码）：
```bash
scp backend/config.yaml ubuntu@${THINKSMART_IP}:/home/ubuntu/thinksmart-desktop/backend/config.yaml
[ -f backend/.netease_session ] && scp backend/.netease_session ubuntu@${THINKSMART_IP}:/home/ubuntu/thinksmart-desktop/backend/.netease_session
```

---

## 五、阶段 3：真机端零 GitHub 安装 Python 后端依赖

**切回 ThinkSmart View SSH 终端**：

```bash
cd /home/ubuntu/thinksmart-desktop/backend

# 1. 创建虚拟环境并激活
python3 -m venv .venv
source .venv/bin/activate

# 2. 全局配置清华 PyPI 国内镜像（连同构建隔离环境一起走国内源）
pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple
pip config set global.trusted-host pypi.tuna.tsinghua.edu.cn
# （备选阿里云源：https://mirrors.aliyun.com/pypi/simple/）

# 3. 升级基础打包工具
pip install --upgrade pip setuptools wheel

# 4. 本地安装从 Mac 传来的 pyncm 离线包（自动从清华源装齐 requests/pycryptodome 等 5 个依赖，不碰 GitHub）
pip install ./vendor/pyncm-*.whl

# 5. 安装项目本体 + 语音/硬件依赖 + segno（注意：不写 music 组，避开 pyproject.toml 里的 github URL）
#    若是从旧版本增量升级到 MDTC 唤醒引擎，在已有 .venv 中同样执行此行以补装 onnxruntime>=1.19.0
pip install -e ".[voice,hardware]" "segno>=1.6.1"

# 6. 清理 pip 缓存节省 eMMC 空间
pip cache purge
```

### 依赖导入与默认唤醒权重校验自检
```bash
(cd /home/ubuntu/thinksmart-desktop/backend/models && sha256sum -c kws_mdtc_xiaomiao.sha256)
/home/ubuntu/thinksmart-desktop/backend/.venv/bin/python -c "
import fastapi, uvicorn, httpx, pydantic, yaml, websockets, PIL
import pyncm, segno, sounddevice, numpy, sherpa_onnx, onnxruntime, smbus2
assert hasattr(sherpa_onnx, 'OnlineSpeechDenoiser'), 'sherpa-onnx 版本过旧，需 >=1.12.0'
assert hasattr(sherpa_onnx, 'VoiceActivityDetector')
assert hasattr(sherpa_onnx, 'KeywordSpotter')
print('ALL PYTHON DEPENDENCIES OK! sherpa-onnx =', sherpa_onnx.__version__, 'onnxruntime =', onnxruntime.__version__)
"
```
看到 `kws_mdtc_xiaomiao.onnx: OK` 与 `ALL PYTHON DEPENDENCIES OK!` 即说明后端依赖与默认权重均已就位。

> **极端无公网兜底方案（若目标机连清华 PyPI 也无法访问）**：
> 在 Mac 上一次性下载所有 Linux ARM64 离线 wheel 到 `backend/vendor/wheels/` 后再 `rsync` 上机：
> ```bash
> # 在 Mac 执行（需对应真机 Python 版本，Ubuntu 24.04 默认为 3.12）
> mkdir -p backend/vendor/wheels
> cp backend/vendor/pyncm-*.whl backend/vendor/wheels/
> pip download -i https://pypi.tuna.tsinghua.edu.cn/simple \
>   --dest backend/vendor/wheels \
>   --platform manylinux_2_17_aarch64 --platform manylinux2014_aarch64 \
>   --python-version 3.12 --only-binary=:all: \
>   fastapi "uvicorn[standard]" httpx pydantic pyyaml python-multipart websockets \
>   pillow segno sounddevice numpy "sherpa-onnx>=1.12.0" "onnxruntime>=1.19.0" smbus2 \
>   requests pycryptodome mutagen colorama coloredlogs setuptools wheel
> ```
> 同步到真机后离线安装：
> ```bash
> pip install --no-index --find-links=./vendor/wheels ./vendor/wheels/pyncm-*.whl
> pip install --no-index --find-links=./vendor/wheels --no-build-isolation -e ".[voice,hardware]" "segno>=1.6.1"
> ```

---

## 六、阶段 4：准备配置、验证屏幕切换并冷重启

在 ThinkSmart View SSH 终端执行幂等配置脚本（取代所有手工复制步骤）：

```bash
cd /home/ubuntu/thinksmart-desktop
bash deploy/scripts/apply-device-config.sh --prepare-only
bash deploy/scripts/activate-kiosk.sh
# （可选）确认新桌面正常后，用带防失联门禁的脚本安全卸载 KDE/SDDM：
bash deploy/scripts/purge-kde-safe.sh
sudo systemctl reboot
```

准备脚本安装文件及权限，保留当前显示管理器。激活脚本验证配置、Python 环境和后端健康后试启动 Sway，确认 Kiosk 窗口、触摸屏和 `gpio-keys` 全部出现再切换开机入口。验证失败时恢复原显示管理器和先前运行的传感器服务。只有提示新界面验证完成后才重启。

上述脚本完成以下真机必需项：
1. **硬件、网络权限与免密关机**：安装 `udev` 背光/I2C 规则、加入 `video,i2c,netdev,input` 组、安装 `polkit/45-thinksmart-networkmanager.rules` 供后台扫描及切换 Wi-Fi、安装 `sudoers` 免密 `halt/reboot` 与 `udevadm trigger`（供冷开机输入设备补发），并禁用/屏蔽上游系统级 `screen-wake.service`（防止其绕过后端改写背光导致息屏黑屏常亮）。
2. **内存与磁盘（eMMC 写保护）**：配置 1 GB `zram`（lz4）、纯内存 `journald`（`Storage=volatile` / `RuntimeMaxUse=16M` / `MaxLevelStore=info`，并清理 `/var/log/journal`）、后端 `--no-access-log`；启用 `deploy/systemd/tmp.mount` 将 `/tmp` 挂载为 `192M` 限额 `tmpfs`（重启后生效，避免破坏当前会话 `/tmp` 套接字；大包解压/安装可用 `TMPDIR=/var/tmp`），WebKit 缓存与运行态临时文件均驻留内存/tmpfs（默认不落盘写日志，排障可在设置页临时开启 4 MB 调试日志写盘）；安装 `/etc/systemd/coredump.conf.d/99-no-coredump.conf` 并关闭 `apport` 与 KDE `baloo` 防止崩溃转储拖垮 2 GB RAM 与 8 GB eMMC，写入 `/etc/sysctl.d/99-quiet-console.conf` 防止内核警告刷屏覆盖画面。
3. **Wi-Fi 省电关闭、CN 监管域持久化与 SSH 防丢包**：写入 `/etc/NetworkManager/conf.d/99-wifi-powersave-off.conf`（`wifi.powersave = 2`）、`/etc/modprobe.d/99-thinksmart-regdom.conf`（`options cfg80211 ieee80211_regdom=CN`）与 `/etc/ssh/sshd_config.d/99-thinksmart-ipqos.conf`（`IPQoS none`，防止企业 Wi-Fi WMM / `ath10k_sdio` 丢弃 DSCP `af21`/`cs1` 导致 SSH 握手超时或卡顿）。
   * `thinksmart-wifi-watchdog.timer` 每 90 秒探测网关，在连续失败且邻居无法解析时恢复连接；配置 `Asia/Shanghai` 时区与 `99-thinksmart-timesync.conf` 的 NTP 源，避免原镜像时间偏差。
4. **WirePlumber 0.4 `S16LE` 锁定与蓝牙防劫持（优先级 `<90`）**：安装 `deploy/wireplumber/55-thinksmart-s16.lua` 与 `deploy/wireplumber/55-thinksmart-bluetooth.lua`（优先级 `55`，确保在 `90-enable-all.lua` 之前加载），修复上游 `99-cd18781y-alsa.lua` 节点名落空且晚于 `90-enable-all.lua` 导致的 `S24` 近乎无声与功放休眠吞音问题，限制蓝牙仅用 A2DP 角色并禁用 `bluez_input.*`；同时清理旧 `99-thinksmart-s16.lua` 与会导致高通 `q6asm-dai` 崩溃的旧 `99-thinksmart-aec.conf`，并立即重启 WirePlumber 生效。安装 `pulseaudio-utils` 与 `libspeexdsp1`；后端独立订阅内置扬声器 monitor 并在采音后执行软件 AEC，保留原生 HiFi 输出。
5. **Kiosk 横屏与物理音量键**：安装 `deploy/sway/config`（`DSI-1 transform 270` + `input type:touch map_to_output DSI-1` + 物理音量键调用 `/api/system/volume/step` 触发顶部音量胶囊 HUD）、`deploy/kiosk/launch-sway.sh`（等待 `/dev/dri/card0` 和 udev 事件）、`ensure-sway-inputs.sh`（冷启动若 Sway 未注册触摸屏或 GPIO 按键，则重新发送 input 设备 add 事件）、GPU 启动守护器 `deploy/kiosk/launch-kiosk.py`（默认 GTK4 NGL + WebKit ALWAYS/DMA-BUF GPU 合成，`FD_MESA_DEBUG=sysmem,noubwc` + 4 线程 Skia CPU 瓦片光栅化彻底规避 Adreno 506 `SkiaGPUWorker` GPU Fault，检测到心跳超时或 Sway `GL_CONTEXT_LOST` 自动恢复）、禁用抢占 `tty1` 的 `getty@tty1.service` 并启用 `greetd`。
6. **后台自启**：启用 `loginctl enable-linger ubuntu` 与 `thinksmart-backend.service`（最多等待 30 秒内置 Source 就绪）。

---

## 七、阶段 5：真机验收与排障速查

### 1. 运行硬件与运行时一键自检脚本
```bash
cd /home/ubuntu/thinksmart-desktop
bash deploy/scripts/m0-smoke-test.sh
```
核对全部 7 项输出，并执行互动验收：
* 根分区剩余 > 3 GB、`zram0` 已启用；
* `/sys/class/backlight/*/brightness` 属组为 `video` 且可写；
* VCNL4200 后端确认 smbus2:i2c-0 或已绑定的 IIO，系统状态无传感器错误；
* UCM2 HiFi 麦克风（2ch）与扬声器就绪、S16LE 生效；
* `greetd` / `sway` / `mpv` / `WebKitGTK 6.0` 全部 `OK`；
* `sudo -l` 显示 `systemctl halt` / `systemctl reboot` 免密规则生效。

### 2. 接口与语音前端在线验证
```bash
curl -s http://127.0.0.1:8765/api/health && echo ""
curl -s http://127.0.0.1:8765/api/voice/status | python3 -m json.tool
```
确认以下关键字段均为预期值：
* `"spa_ready": true`
* `"kws_running": true`、`"active_kws_engine": "mdtc-onnx"`、`"active_wake_word": "小喵小喵"`、`"active_kws_model": "kws_mdtc_xiaomiao.onnx"`（若切换自定义词，需核对 `active_wake_word` 与 `configured_wake_word` 一致）
* `"audio_frontend.input_channels": 2`
* `"audio_frontend.beamforming_active": true`
* `audio_frontend.enc_enabled` 应与设备配置一致。未启用 ENC 时 `enc_active: false` 是正常状态；GTCRN 启用且模型加载成功才会报告 active。样例配置默认启用，A53 低负载配置可关闭。
* `"audio_frontend.vad_backend": "silero_vad"`
* `amixer -c cd18781y cget "name=TX1 Digital Volume"` 与 `amixer -c cd18781y cget "name=TX2 Digital Volume"` 均显示 `values=105`（+21 dB）。后端在采音流打开及事件驱动音频刷新时恢复双麦数字增益，防止初始化后的 0 dB 弱信号无法触发 VAD。
* 内置扬声器持续播放期间核对 `audio_frontend.aec_diagnostics.reference_fresh`、`aec_active`，并观察 `processed_blocks` 是否增长。开启语音打断且参考有效时 `barge_in_active` 应为 true。本机参考流已连接而处于空闲时，`aec_standby` 可为 true，设置页显示「待机，播放时接入」。`quiet_barge_in_active` 表示安静的思考阶段允许关键词打断。用真人唤醒与转写结果验收，处理块数和能量比只用于定位问题。

### 3. 真机互动验收

- 确认系统时区与所在地一致（例如 `sudo timedatectl set-timezone Asia/Taipei`），时钟及语音报时应一致。

- 打开自动亮度，遮挡或照亮传感器，检查系统页光照读数、亮度与手动配置；息屏后背光值为 10，靠近传感器或首次触摸应唤醒。
- 手机打开页面时，设备息屏计时保持独立。
- 播放歌曲、按物理音量键，连接并关闭指定蓝牙音箱，检查回落和双麦稳定性。
- 息屏时喊唤醒词，确认背光恢复并显示语音胶囊。等待本地应答播完后再讲话，分别验证本地「降低音量」、需要模型处理的问句、静默退出与播报打断。在设置与音乐页重复短按，确认单次触摸只执行一次。
- 测试 KWS 刚启动时点麦、唤醒应答刚结束就接话、接话过程中停止、播报打断，以及听写期间断开手机连接再连回。测试浏览器麦切换需使用 HTTPS 或本机回环地址。对照 `/api/voice/status` 的采音、ASR 与 TTS 阶段计时，并记录音频输出和 ENC 状态。各计时含义见 [语音交接约束与回归入口](./DESIGN.md#342-语音交接约束与回归入口)。
- 重启后台检查队列、播放模式、进度和登录状态恢复。检查网页入口引用的哈希与本次构建一致，确认 `journalctl -u greetd` 及 `/tmp/kiosk.log` 正常。
- 确认上游 idle-blanker、screen-wake-daemon、vcnl4200-proximity-daemon 与 rotation-daemon 已停用。

### 4. 日常更新与安全关机提醒
* **日常更新**。在开发机执行 `npm --prefix frontend run build`，重跑阶段 2 的第一条同步命令，保留设备上的配置、相册、播放状态与调试日志。同步完成后在真机执行 `systemctl --user restart thinksmart-backend.service`，等 `/api/health` 返回 `spa_ready: true` 后再刷新前端。Kiosk 脚本或触控配置变化时执行 `sudo systemctl restart greetd`。服务与系统模板变化时按阶段 4 重新应用对应配置，依赖或模型变更时才补同步。
* **查看后台日志**：`journalctl --user -u thinksmart-backend.service -f`
* **安全关机（重要）**：ThinkSmart View 无物理电源键，插电执行 `poweroff` 会自动重启。请通过界面「设置 → 系统与电源 → 安全关机」或 SSH 执行 `sudo systemctl halt`，**等待屏幕完全熄灭满 10 秒后再拔除电源**。

### 5. 常见问题速查
| 现象 | 原因与解决办法 |
| :--- | :--- |
| 冷开机黑屏 / `greetd` 处于 `<defunct>` | 确认已执行 `sudo systemctl disable --now getty@tty1.service` 且 `/etc/greetd/config.toml` 指向 `deploy/kiosk/launch-sway.sh` |
| 开机报 `launch-sway.sh: Permission denied` | 执行 `chmod +x ~/thinksmart-desktop/deploy/kiosk/launch-sway.sh`，安装新版 `deploy/greetd/config.toml`（通过 `/bin/bash` 启动脚本），再执行 `sudo systemctl restart greetd` |
| GPU 模式画面异常 | 启动守护器会在 35 秒未收到渲染心跳后自动切换软件模式。检查 `/tmp/kiosk.log` 中的 GTK/WebKit 模式与回退日志；需要手动固定软件模式时，在 Sway 的 Kiosk 启动命令前加 `env THINKSMART_KIOSK_RENDERER=software`。 |
| 卸载 `sddm` 后冷开机变成黑屏字符终端（`tty1` 无界面） | Debian/Ubuntu 的 `sddm` 卸载钩子会删除 `/etc/systemd/system/display-manager.service` 符号链接；卸载 KDE/SDDM 后**必须**再执行一次 `sudo systemctl enable --force greetd.service` 重建链接后再重启 |
| 卸载 KDE/SDDM 重启后 Wi-Fi 不再自动连网 | 原版 KDE `plasma-nm` 默认把 Wi-Fi 密码存在 KWallet（`psk-flags=1`），卸载 KDE 后 NetworkManager 读不到密码；新版本 `apply-device-config.sh` 已自动将当前 Wi-Fi 密码迁移为系统级 `psk-flags=0`。若已重启断网，直接在 ThinkSmart 屏幕「设置 → 网络」用内置触控键盘重连一次 Wi-Fi 即可（`nmcli` 会保存为系统级连接，永久生效） |
| `pactl list short sinks` 只剩 `auto_null` 且 `wireplumber` 报 `alsa.lua:200: table index is nil` | KDE Neon 的 `plasmon.sources` 把 `pipewire` 滚升到 1.6.x，与 `wireplumber 0.4.17` 冲突；禁用 `plasmon.sources`、删 `99-neon.pref`，把 `pipewire*` / `libspa-0.2-*` 回退对齐 Ubuntu 24.04 LTS `1.0.5-*` 后重启 PipeWire/WirePlumber |
| 企业多 AP Wi-Fi 下 SSH 频繁 `Connection timed out during banner exchange` | ① 安装 `deploy/ssh/99-thinksmart-ipqos.conf`（`IPQoS none`）且客户端加 `-o IPQoS=none -o KexAlgorithms=curve25519-sha256`；② 用 `sudo nmcli con mod "<SSID>" 802-11-wireless.bssid <强信号5G_BSSID> wifi.powersave 2 && sudo nmcli con up "<SSID>"` 锁定信号最强的 5 GHz AP 防漫游 |
| 扬声器几乎无声、仍显示 `s24-32le` 或双麦波形畸变 | 确认 `~/.config/wireplumber/main.lua.d/55-thinksmart-s16.lua` 存在（文件名必须 `< 90` 以早于 `90-enable-all.lua` 加载）且已删除旧 `99-thinksmart-s16.lua`，重启 WirePlumber 后确认 `pactl list short sinks/sources` 显示为 `s16le 2ch 48000Hz` |
| 设备负载异常飙高（10–30+）、SSH 卡死或出现大量 `apport`/`baloo` 进程 | `KDE neon` 默认 `baloo_file_extractor` 崩溃会触发 `apport` + `systemd-coredump` 死亡螺旋；运行 `apply-device-config.sh --prepare-only`（或手动停用 `apport`/`baloo` 并写入 `99-no-coredump.conf`、清理 `/var/lib/systemd/coredump/*`）并启用 `zramswap` |
| `apt upgrade` 后声卡或 Wi-Fi 失效 | `rickx` 定制内核开启 KCFI，`snd-soc-tas5782m-dbg.ko`（需 `clang-18`）与 `ath10k_core.ko` 补丁强绑定当前内核，请勿随意覆盖/升级内核模块 |
| 屏幕滚 `q6asm-dai ... (-22)` 且声卡变 `off` | 检查并删除遗留的 `~/.config/pipewire/pipewire.conf.d/99-thinksmart-aec.conf*`，停用实验性 `thinksmart-aec.service`（若曾安装），必要时重启设备并恢复 HiFi；软件 AEC 可在设置中关闭，原生采音无需重开 |
| `sounddevice` 报错 `Error querying device -1` | 补装 `sudo apt install -y pipewire-alsa libportaudio2` 后重启后端服务 |
| 唤醒正常但说话后自动退出 | 检查 `GET /api/voice/status` 的 `capture` 字段及 `amixer -c cd18781y cget "name=TX1 Digital Volume"` / `"name=TX2 Digital Volume"`；双通道应为 `values=105`（+21 dB），避免 0 dB 导致 VAD 漏检 |
| 画面是横屏但上下颠倒 | 修改 `~/.config/sway/config` 中 `output DSI-1 transform 270` 为 `90`，重启 `greetd` |
| 首次加组后背光/I2C 仍提示无权限 | `usermod -aG video,i2c ubuntu` 需冷重启设备（`sudo systemctl reboot`）让用户会话继承新组权限 |
