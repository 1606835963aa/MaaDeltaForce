from __future__ import annotations

import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    ComboBox,
    FluentIcon,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SettingCardGroup,
    SpinBox,
    StrongBodyLabel,
    SwitchButton,
    TitleLabel,
)

from agent.craft_service import PROJECT_ROOT
from gui.state import AppState
from gui.theme import surface_palette


class SettingsRowCard(CardWidget):
    """统一风格的横向设置项卡片。"""

    def __init__(self, title: str, desc: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(64)
        self.h_layout = QHBoxLayout(self)
        self.h_layout.setContentsMargins(18, 12, 18, 12)
        self.h_layout.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(2)
        self.title_lbl = StrongBodyLabel(title, self)
        self.desc_lbl = CaptionLabel(desc, self)
        self.desc_lbl.setWordWrap(True)
        left.addWidget(self.title_lbl)
        left.addWidget(self.desc_lbl)
        self.h_layout.addLayout(left, 1)

    def add_control(self, widget: QWidget) -> None:
        self.h_layout.addWidget(widget)

    def refresh_theme(self) -> None:
        pal = surface_palette()
        self.desc_lbl.setStyleSheet(f"color: {pal['muted']};")


class SettingsPage(ScrollArea):
    """自动化参数、满仓通知与界面外观设置页。"""

    theme_changed = Signal(str)  # dark | light | auto

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.setObjectName("settingsPage")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 22, 28, 28)
        layout.setSpacing(18)

        layout.addWidget(TitleLabel("系统设置", container))
        self._cards: list[SettingsRowCard] = []

        # === Group 1: Automation & Controller ===
        grp_auto = SettingCardGroup("自动化与控制器", container)

        if self.state.is_release_mode:
            c_ctrl = SettingsRowCard("运行方式", "推荐使用后台云游戏外壳，不占用键鼠；也可切换为本地游戏客户端", container)
            self.combo_ctrl = ComboBox(c_ctrl)
            self.combo_ctrl.addItems(["后台云游戏外壳 (推荐)", "本地游戏客户端"])
            self.combo_ctrl.setFixedWidth(210)
        else:
            c_ctrl = SettingsRowCard("控制器后端", "自动模式：prod 使用 Win32 后台外壳，dev 使用 CDP 远程调试", container)
            self.combo_ctrl = ComboBox(c_ctrl)
            self.combo_ctrl.addItems(["自动 (推荐)", "cloud (Win32 后台外壳)", "cdp (远程调试端口)", "native (本地客户端)"])
            self.combo_ctrl.setFixedWidth(210)
        c_ctrl.add_control(self.combo_ctrl)
        grp_auto.addSettingCard(c_ctrl)
        self._cards.append(c_ctrl)

        self.spin_cdp = SpinBox(container)
        self.spin_cdp.setRange(1024, 65535)
        self.spin_cdp.setFixedWidth(140)
        if not self.state.is_release_mode:
            c_cdp = SettingsRowCard("DEV 调试端口 (CDP)", "配合 launch_cloud_shell.py --env dev 使用的本地端口", container)
            c_cdp.add_control(self.spin_cdp)
            grp_auto.addSettingCard(c_cdp)
            self._cards.append(c_cdp)
        else:
            self.spin_cdp.hide()

        c_keep = SettingsRowCard("云游戏保活间隔（秒）", "循环等待制造期间定期发送后台防踢悬停，防止云游戏闲置断线", container)
        self.spin_keepalive = SpinBox(c_keep)
        self.spin_keepalive.setRange(30, 1800)
        self.spin_keepalive.setSingleStep(30)
        self.spin_keepalive.setFixedWidth(140)
        c_keep.add_control(self.spin_keepalive)
        grp_auto.addSettingCard(c_keep)
        self._cards.append(c_keep)

        c_retry = SettingsRowCard("满仓后复检间隔（秒）", "所有可操作制造台均因仓库空间不足暂停时的休眠复检周期", container)
        self.spin_retry = SpinBox(c_retry)
        self.spin_retry.setRange(60, 7200)
        self.spin_retry.setSingleStep(300)
        self.spin_retry.setFixedWidth(140)
        c_retry.add_control(self.spin_retry)
        grp_auto.addSettingCard(c_retry)
        self._cards.append(c_retry)

        self.sw_draw = SwitchButton(container)
        if not self.state.is_release_mode:
            c_draw = SettingsRowCard("保存识别可视化调试图", "开启后将把每次 OCR/模板匹配标注图写入 debug/<env>/vision/", container)
            c_draw.add_control(self.sw_draw)
            grp_auto.addSettingCard(c_draw)
            self._cards.append(c_draw)
        else:
            self.sw_draw.hide()

        layout.addWidget(grp_auto)

        # === Group 2: Stash Alert Notification (Plan A) ===
        grp_notify = SettingCardGroup("满仓告警通知（安全方案 A · 绝不自动售卖）", container)

        c_wh = SettingsRowCard("Webhook 推送地址", "兼容飞书 / 钉钉 / 企业微信 / 通用 JSON Webhook，仓库满时立即推送提醒", container)
        self.edit_webhook = LineEdit(c_wh)
        self.edit_webhook.setPlaceholderText("https://open.feishu.cn/open-apis/bot/v2/hook/...")
        self.edit_webhook.setMinimumWidth(320)
        self.btn_test_wh = PushButton(FluentIcon.SEND, "发送测试", c_wh)
        c_wh.add_control(self.edit_webhook)
        c_wh.add_control(self.btn_test_wh)
        grp_notify.addSettingCard(c_wh)
        self._cards.append(c_wh)

        layout.addWidget(grp_notify)

        # === Group 3: Appearance & Tray ===
        grp_ui = SettingCardGroup("外观与系统托盘", container)

        c_theme = SettingsRowCard("界面主题模式", "支持 Windows 11 原生深色 / 浅色与跟随系统主题", container)
        self.combo_theme = ComboBox(c_theme)
        self.combo_theme.addItems(["深色模式 (推荐)", "浅色模式", "跟随系统"])
        self.combo_theme.setFixedWidth(180)
        c_theme.add_control(self.combo_theme)
        grp_ui.addSettingCard(c_theme)
        self._cards.append(c_theme)

        c_tray = SettingsRowCard("关闭窗口时最小化到系统托盘", "挂机时点击右上角关闭按钮将隐藏到右下角托盘继续后台运行", container)
        self.sw_tray = SwitchButton(c_tray)
        c_tray.add_control(self.sw_tray)
        grp_ui.addSettingCard(c_tray)
        self._cards.append(c_tray)

        layout.addWidget(grp_ui)

        # Save + Shortcuts bar
        bot = QHBoxLayout()
        bot.setSpacing(10)
        self.btn_save_all = PrimaryPushButton(FluentIcon.SAVE, "保存全部设置", container)
        self.btn_open_root = PushButton(FluentIcon.FOLDER, "打开项目目录", container)
        self.btn_open_caps = PushButton(FluentIcon.PHOTO, "打开截图目录", container)
        bot.addWidget(self.btn_save_all)
        bot.addWidget(self.btn_open_root)
        bot.addWidget(self.btn_open_caps)
        bot.addStretch(1)
        layout.addLayout(bot)
        layout.addStretch(1)

        self._load_values()
        self._connect_signals()
        self.refresh_theme()

    def _load_values(self) -> None:
        gs = self.state.gui_settings
        ucfg = self.state.get_user_config()

        if self.state.is_release_mode:
            self.combo_ctrl.setCurrentIndex(1 if str(gs.get("controller", "auto")) == "native" else 0)
        else:
            ctrl_map = {"auto": 0, "cloud": 1, "cdp": 2, "native": 3}
            self.combo_ctrl.setCurrentIndex(ctrl_map.get(str(gs.get("controller", "auto")), 0))
        self.spin_cdp.setValue(int(gs.get("cdp_port", 9229)))
        self.sw_draw.setChecked(bool(gs.get("save_draw", False)))

        theme_map = {"dark": 0, "light": 1, "auto": 2}
        self.combo_theme.setCurrentIndex(theme_map.get(str(gs.get("theme", "dark")), 0))
        self.sw_tray.setChecked(bool(gs.get("minimize_to_tray", True)))

        self.spin_keepalive.setValue(int(ucfg.get("cloud_keepalive_interval") or 180))
        self.spin_retry.setValue(int(ucfg.get("stash_full_retry_interval") or 1800))
        self.edit_webhook.setText(str(ucfg.get("notify_webhook_url") or ""))

    def _connect_signals(self) -> None:
        self.btn_save_all.clicked.connect(self._on_save_all)
        self.btn_test_wh.clicked.connect(lambda: self.state.test_webhook(self.edit_webhook.text()))
        self.combo_theme.currentIndexChanged.connect(self._on_theme_selected)
        self.btn_open_root.clicked.connect(lambda: os.startfile(str(PROJECT_ROOT)))
        self.btn_open_caps.clicked.connect(self._open_captures_dir)

    def refresh_theme(self) -> None:
        for c in self._cards:
            c.refresh_theme()

    def _on_theme_selected(self, idx: int) -> None:
        mode = {0: "dark", 1: "light", 2: "auto"}.get(idx, "dark")
        self.state.save_gui_settings({"theme": mode})
        self.theme_changed.emit(mode)

    def _on_save_all(self) -> None:
        if self.state.is_release_mode:
            ctrl = "native" if self.combo_ctrl.currentIndex() == 1 else "cloud"
        else:
            ctrl = {0: "auto", 1: "cloud", 2: "cdp", 3: "native"}.get(self.combo_ctrl.currentIndex(), "auto")
        theme_mode = {0: "dark", 1: "light", 2: "auto"}.get(self.combo_theme.currentIndex(), "dark")
        self.state.save_gui_settings(
            {
                "controller": ctrl,
                "cdp_port": int(self.spin_cdp.value()),
                "save_draw": bool(self.sw_draw.isChecked()),
                "theme": theme_mode,
                "minimize_to_tray": bool(self.sw_tray.isChecked()),
            }
        )
        self.state.save_user_config_fields(
            {
                "cloud_keepalive_interval": int(self.spin_keepalive.value()),
                "stash_full_retry_interval": int(self.spin_retry.value()),
                "notify_webhook_url": self.edit_webhook.text().strip(),
            }
        )
        self.state.toast_requested.emit("success", "设置已保存", "自动化参数与界面配置已写入磁盘")

    def _open_captures_dir(self) -> None:
        env = str(self.state.gui_settings.get("env", "prod"))
        target = PROJECT_ROOT / "captures" / ("dev" if env == "dev" else "")
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))
