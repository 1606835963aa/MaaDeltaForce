# DeltaForceMaa

基于 **MaaFramework + PP-OCRv6 + WebView2 后台云游戏外壳 + Windows 11 Fluent GUI** 构建的《三角洲行动》特勤处后台自动收菜与制造工具。

## 核心特性

- **真正后台运行，不占用键鼠**：通过 WebView2 云游戏套壳浏览器（腾讯 START 云游戏）+ Win32 `PrintWindow` / `PostMessage` 后台控制，挂机期间不影响正常办公与娱乐。
- **全流程自动进入特勤处**：支持从 START 网页自动启动游戏、处理加载/排队、选择烽火地带模式、跳过活动弹窗与 3D 备战室并进入特勤处升级制造页。
- **联机每小时最高利润规划**：接入 `moligod.com` 实时特勤处行情，按每小时净收益自动选择 4 大制造台（技术中心 / 工作台 / 制药台 / 防具台）最优产物，自动检测未解锁/门槛物品并持久化排除与顺延备选。
- **新版一键补齐 & 满仓安全保护（方案 A）**：完整适配新版「一键补齐清单」购买流程；领取产物时实时捕捉瞬时「仓库空间不足」提示，自动跳过满仓制造台并继续运行其余部门，绝不自动售卖仓库物资，同时支持本地告警记录与飞书/钉钉/通用 Webhook 推送。
- **现代 Windows 11 Fluent 桌面界面**：基于 `PySide6-Fluent-Widgets` 构建，提供总览控制台、4 制造台实时倒计时、实时收益榜、可视化静态队列编辑器、终端着色日志与系统托盘后台挂机。
- **免依赖便携发布**：内置脚本可一键打包嵌入式 Python 3.11 + 原生 Win32 启动器 `DeltaForceMaa.exe`，目标 Windows 电脑无需安装 Python 即可解压即用。

---

## 快速开始

### 方式一：直接使用便携发布版（推荐普通用户）
1. 在 Releases 页面下载 `DeltaForceMaa-vX.Y.Z-win64-portable.zip` 并解压到任意目录。
2. 双击 **`DeltaForceMaa.exe`** 启动控制台。
3. 点击「启动云游戏外壳」，在弹出的浏览器窗口中登录 START 云游戏账号。
4. 点击「启动无人值守循环」或「单次收菜并制造」即可。

### 方式二：源码开发环境运行
```powershell
# 1. 创建 Python 3.11 虚拟环境并安装依赖（推荐 uv）
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -r requirements.txt

# 2. 启动桌面 GUI
.\.venv\Scripts\python.exe gui_app.py
# 或双击根目录 start_gui.bat
```

### 一键构建 Windows 免依赖便携包
需要已安装 `uv` 与 MinGW-w64（`gcc` / `windres`）：
```powershell
.\.venv\Scripts\python.exe -X utf8 tools\build_release.py --version 1.0.0
```
产物输出至 `release\DeltaForceMaa-v1.0.0-win64-portable\` 与 `.zip`。如需生成标准安装向导，可用 Inno Setup 6 编译 [DeltaForceMaa.iss](tools/installer/DeltaForceMaa.iss)。

---

## 项目目录结构

```text
├── gui_app.py                  # Windows 11 Fluent GUI 入口
├── maa_runner.py               # MaaFramework 命令行任务运行器
├── launch_cloud_shell.py       # WebView2 云游戏外壳启动器（支持 prod/dev 隔离）
├── capture_screen.py           # 后台截图与 PP-OCRv6 坐标诊断工具
├── cdp_controller.py           # CDP 远程调试控制器（dev 环境使用）
├── fetch_crafting_profits.py   # moligod.com 特勤处实时行情拉取模块
├── interface.json              # MaaFramework ProjectInterface V2 清单
├── config.yaml                 # 特勤处物品词典、基础坐标与匹配阈值
├── user_config.yaml            # 静态制造队列与保活/满仓通知配置
├── agent/                      # MaaFramework CustomAction 业务编排
├── gui/                        # PySide6-Fluent-Widgets 桌面界面模块
├── resource/                   # Pipeline JSON、PP-OCRv6 模型、模板与图标
├── cloud-shell/                # WebView2 云游戏外壳程序与注入脚本
├── config/                     # MaaFramework 全局选项与排除清单
├── scripts/                    # 开发调试用辅助批处理脚本
└── tools/                      # 图标替换、便携包构建与 Inno Setup 脚本
```

---

## 致谢（Acknowledgements）

- [**DeltaForceSS**](https://github.com/yi-zelin/DeltaForceSS)：本项目的最初灵感来源，特勤处制造自动化思路与基础物品清单设计深受其启发。本项目已基于 MaaFramework 独立重写全部代码。
- [**MaaFramework**](https://github.com/MaaXYZ/MaaFramework)：强大高效的图像识别、PP-OCR 与 Pipeline 自动化框架。
- [**PySide6-Fluent-Widgets**](https://github.com/zhiyiYo/PySide6-Fluent-Widgets)：精美的 Windows 11 Fluent Design Qt 组件库。
- [**moligod.com**](https://moligod.com/)：提供三角洲特勤处制造收益实时快照数据。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源，仅供学习与交流使用。
