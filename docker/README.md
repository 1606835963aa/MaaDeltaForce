# MaaDeltaForce · NAS / Linux 服务器 Docker 部署指南

支持 **ARM64（绿联 DH4300 Plus / 树莓派 / ARM 云主机）** 与 **AMD64（群晖 / 威联通 / 飞牛 fnOS / Unraid / x86 服务器）** 双架构 7×24 小时无人值守收菜，无需在电脑上常开客户端。

---

## 核心特性

- **极低待机内存（实测 ~25–35 MB）**
  - 采用「常驻极简 Web 控制台 + 按需拉起收菜进程」分离架构：等待制造期间彻底关闭 Chromium、Xvfb 与 MaaFramework/OCR 进程，仅保留约 **25–35 MB** 工作集内存（3 个进程，CPU 约 0.03%）。
  - 仅在到点收菜的 3–8 分钟窗口内临时拉起浏览器与识别引擎（峰值约 0.9–1.1 GB），本轮结束后立即优雅退游并全部释放内存。
- **后端上号状态实时可见（6 种状态一目了然）**
  - Web 控制台顶部状态栏与主面板实时显示当前后端是否占用游戏账号：
    - 🟢 **后端未上号（可安心自玩）**
    - 🔴 **正在拉起云游戏（即将上号）** / **后端已上号（云游戏运行中）**
    - 🟡 **正在退游释放账号…**
    - 🟡 **后端已关 · 云端残留释放中**（中途手动中止或异常强退时，诚实提示腾讯 START 远端可能残留约 3 分钟会话）
    - 🔵 **扫码桌面开启（未自动上号）**
- **一键防顶号暂停 & 免打扰时段**
  - 自己上号前在手机或电脑点一下 **「⏸ 暂停防顶号」**（运行中也会立即中止），或配置每日免打扰时段（如 `20:00–23:59`），打游戏期间绝不自动上线顶号。
- **开启循环自动复用已保存倒计时（不重复白上号）**
  - 点击 **「🚀 开启无人值守循环」** 或恢复调度时，优先读取本地已保存的 4 台倒计时缓存（`config/bench_state.json`）；只要 4 个制造台全在制造中且未临近完工，直接进入低内存休眠，无需再白上一次号。
  - 若你在暂停或待机期间自己手动在 PC/手机改动过制造台，点一次 **「⚡ 立即收一次」** 即可立刻重新对齐。
- **优雅退游省云游戏时长**
  - 无论是「单次收菜」还是「无人值守循环」，收完后都会自动通过 `Shift+Tab → 退出游戏 → 确认退出` 优雅退出腾讯 START 云游戏，避免白耗云游戏时长与下次启动弹断线框。
- **按需扫码登录桌面（noVNC）**
  - 平时 VNC 完全关闭（0 内存占用）。首次登录或登录态失效时，点击 **「🔑 扫码登录桌面」** 在浏览器内扫码登录，登录态持久化在 `/data/chrome-profile`，完成后点关闭即可立刻回收内存（忘记关也会在超时后自动关闭）。
- **联机实时最高时薪 & 静态队列双模式**
  - 接入 [moligod.com/crafting](https://moligod.com/crafting) 实时特勤处收益快照，自动按每小时净利排序并支持缺料/未解锁自动顺延；网络不可用时自动回退本地缓存，也可随时切为自定义静态制造队列。

---

## 实测性能参考（绿联 DH4300 Plus · RK3588C 8 核 ARM64）

| 指标 | 实测数据 | 说明 |
| :--- | :--- | :--- |
| 待机工作集内存 | **25 – 36 MB** | 3 个进程，CPU 0.03%，浏览器与 VNC 均为 0 占用 |
| 收菜窗口峰值内存 | **~0.95 – 1.1 GB** | 仅在拉起云游戏收菜的几分钟内占用，结束后立即回收 |
| 单轮巡检耗时（4 台均在制造中） | **~3.5 – 5 分钟** | 含拉起浏览器、进入特勤处、扫描四台与优雅退游 |
| 单轮实际收菜 + 补料 + 开工 | **~5 – 8 分钟** | 视实际需要领取/开造的工作台数量与排队情况而定 |

> **云游戏时长提醒**：按每天自动收 3–4 轮估算，约消耗 15–30 分钟腾讯 START 云游戏时长；可通过设置免打扰时段进一步节省。

---

## 快速部署（Docker Compose）

### 1. 准备目录与启动

```bash
git clone -b feat/linux-docker-webui https://github.com/1606835963aa/MaaDeltaForce.git maadeltaforce
cd maadeltaforce
docker compose up -d --build
```

国内网络构建镜像时，可传入国内镜像源加速 `apt` 与 `pip`（无需修改 Dockerfile）：

```bash
docker build \
  --build-arg APT_MIRROR=mirrors.ustc.edu.cn \
  --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
  -t maadeltaforce-nas:latest \
  -f docker/Dockerfile .
```

也可直接拉取 GitHub Container Registry 自动构建的双架构镜像（`linux/amd64` & `linux/arm64`）：

```yaml
image: ghcr.io/1606835963aa/maadeltaforce:feat-linux-docker-webui
```

### 2. 首次扫码登录与验证

1. 浏览器访问 **`http://<你的NAS或服务器IP>:18080`** 打开控制台。
2. 点击 **「🔑 扫码登录桌面」**，打开提示条中的 noVNC 链接，扫码登录腾讯 START 云游戏《三角洲行动》。
3. （可选建议）首次进入云游戏后，可在左侧「画面设置」中将清晰度设为 **标清 / 720p · 30 帧**，进一步降低无独立显卡设备的软解 CPU 占用。
4. 退出云游戏并回到控制台点击 **「完成登录并关闭释放内存」**。
5. 点击 **「⚡ 立即收一次」** 验证完整自动进图、识别 4 台倒计时、优雅退游与内存回落。
6. 确认无误后点击 **「🚀 开启无人值守循环」**（会直接复用刚才识别好的倒计时进入休眠，无需再次上号）。

---

## 环境变量说明

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `DFM_WEB_PASSWORD` | 空（局域网免密） | 控制台访问密码；**若开启公网穿透或反向代理，强烈建议设置** |
| `DFM_AUTH_SECRET` | 内置默认密钥 | Cookie 签名密钥，配合 `DFM_WEB_PASSWORD` 可自定义随机字符串 |
| `DFM_WEB_PORT` | `8080` | 容器内 Web 控制台监听端口（compose 默认映射到宿主机 `18080`） |
| `DFM_VNC_PORT` | `6080` | 容器内 noVNC 监听端口（compose 默认映射到宿主机 `16080`） |
| `DFM_VNC_PUBLIC_PORT` | `6080` | 宿主机对外映射的 noVNC 端口，供控制台拼接一键跳转链接 |
| `DFM_VNC_PUBLIC_URL` | 空 | 若通过反代/域名访问 noVNC，填入完整 URL 覆盖默认端口拼接 |
| `DFM_RENDER_MODE` | `cpu` | `cpu`（纯 2D 软件合成，低 CPU/内存，默认推荐）或 `swiftshader` |
| `DFM_CDP_SCREENSHOT_FORMAT` | `jpeg` | CDP 截屏格式：`jpeg`（速度快、省内存，推荐）或 `png` |
| `DFM_X11_INPUT` | `1` | Linux 下启用原生 `X11-XTest` 鼠标与滚轮输入，避免云游戏光标不同步 |
| `DFM_CDP_HOVER_DELAY_MS` | `180` | 点击前悬停等待毫秒数，确保 UE5 云游戏按钮触发悬停态 |
| `DFM_CDP_PRESS_HOLD_MS` | `80` | 鼠标左键按住毫秒数，避免高延迟串流丢短点击 |
| `DFM_CHROMIUM_MAX_JS_MB` | `256` | Chromium V8 JS 引擎内存堆软上限（MB） |

---

## 数据持久化目录（`/data`）

挂载卷 `./data:/data` 保存全部状态，升级或重建容器不会丢失登录态与配置：

- `/data/chrome-profile`：腾讯 START 云游戏浏览器登录态缓存
- `/data/config/bench_state.json`：4 个制造台完工绝对时间戳缓存
- `/data/config/profit_plan.json` & `profit_exclude.json`：行情缓存与自动排除名单
- `/data/user_config.yaml`：静态制造队列、退游阈值、提前唤醒秒数与 Webhook 配置
- `/data/web_settings.json` & `web_state.json`：控制台调度设置与状态持久化
- `/data/debug/prod/maafw.log`：MaaFramework 识别与执行日志（排障用）

---

## 常见问题

<details>
<summary><strong>1. 我在电脑上自己收过菜或改了制造台，NAS 会知道吗？</strong></summary>

不会实时感知。本地倒计时来自上一次 NAS 进游戏识别到的缓存。如果你手动改过制造台，在控制台顺手点一下 **「⚡ 立即收一次」** 即可立刻同步最新状态。

</details>

<details>
<summary><strong>2. 控制台预览图为什么是静态快照，不是实时视频？</strong></summary>

为了压低内存和带宽占用，后台收菜时不启动推流/VNC，只在每次识别抓帧时顺手将最新一帧保存为 JPEG 快照供控制台轮询展示。只有在扫码登录需要手动操作时，才会按需拉起 noVNC 实时画面。

</details>

<details>
<summary><strong>3. 联机最高时薪数据来自哪里？会不准吗？</strong></summary>

数据来自第三方社区工具站 [moligod.com/crafting](https://moligod.com/crafting) 的实时快照接口，受交易行实时波动与快照延迟影响，属于估算参考值；若第三方站点临时不可访问，程序会自动回退使用本地缓存，你也可以在控制台切为「静态制造队列」。

</details>

<details>
<summary><strong>4. 为什么安全限制里建议设置 <code>cpus: "3.5"</code> 与 <code>shm_size: "512m"</code>？</strong></summary>

- `cpus: "3.5"` 可防止 8 核 NAS 在短时 OCR 识别期间抢占其他容器/影音服务的 CPU；
- `shm_size: "512m"` 是 Chromium 在容器内稳定解码 720p 云游戏视频流所需的共享内存空间，默认的 `64m` 容易导致标签页崩溃。

</details>
