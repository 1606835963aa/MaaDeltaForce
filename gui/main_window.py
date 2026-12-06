from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QCloseEvent, QColor
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
from qfluentwidgets import (
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    MSFluentWindow,
    NavigationItemPosition,
    Theme,
    setTheme,
    setThemeColor,
)

from gui.pages.dashboard import DashboardPage
from gui.pages.logs import LogPage
from gui.pages.profit import ProfitPage
from gui.pages.queue import QueuePage
from gui.pages.settings import SettingsPage
from gui.state import AppState
from gui.theme import ACCENT_COLOR, build_app_icon


class MainWindow(MSFluentWindow):
    """DeltaForceMaa Windows 11 Fluent 主窗口。"""

    def __init__(self) -> None:
        super().__init__()
        self.state = AppState(self)
        self._force_quit = False

        # 使用稳定的自定义 Fluent 深/浅背景色，避免 Win10/Win11 浅色系统下 Mica 透白导致深色白字不可见
        self.setMicaEffectEnabled(False)
        self.setCustomBackgroundColor(QColor("#F3F6FA"), QColor("#14181E"))

        self._apply_theme(str(self.state.gui_settings.get("theme", "dark")))
        setThemeColor(str(self.state.gui_settings.get("accent_color", ACCENT_COLOR)))

        self.setWindowTitle("DeltaForceMaa · 特勤处自动化控制台")
        self.app_icon = build_app_icon(64)
        self.setWindowIcon(self.app_icon)
        self.resize(1160, 780)
        self.setMinimumSize(980, 680)

        # Sub-pages
        self.dashboard_page = DashboardPage(self.state, self)
        self.profit_page = ProfitPage(self.state, self)
        self.queue_page = QueuePage(self.state, self)
        self.log_page = LogPage(self.state, self)
        self.settings_page = SettingsPage(self.state, self)

        self._init_navigation()
        self._init_tray()
        self._connect_signals()
        self._center_on_screen()

    def _init_navigation(self) -> None:
        self.addSubInterface(self.dashboard_page, FluentIcon.HOME, "总览")
        self.addSubInterface(self.profit_page, FluentIcon.MARKET, "收益榜")
        self.addSubInterface(self.queue_page, FluentIcon.EDIT, "队列")
        self.addSubInterface(self.log_page, FluentIcon.COMMAND_PROMPT, "日志")
        self.addSubInterface(
            self.settings_page,
            FluentIcon.SETTING,
            "设置",
            position=NavigationItemPosition.BOTTOM,
        )
        self.switchTo(self.dashboard_page)

    def _init_tray(self) -> None:
        self.tray_icon = QSystemTrayIcon(self.app_icon, self)
        self.tray_icon.setToolTip("DeltaForceMaa · 特勤处自动化控制台")

        menu = QMenu(self)
        act_show = QAction("显示主界面", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_stop = QAction("停止当前任务", self)
        act_stop.triggered.connect(self.state.stop_maa_task)
        act_quit = QAction("彻底退出", self)
        act_quit.triggered.connect(self._quit_app)

        menu.addAction(act_show)
        menu.addAction(act_stop)
        menu.addSeparator()
        menu.addAction(act_quit)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    def _connect_signals(self) -> None:
        self.state.toast_requested.connect(self._show_toast)
        self.dashboard_page.jump_to_logs.connect(lambda: self.switchTo(self.log_page))
        self.settings_page.theme_changed.connect(self._on_theme_changed)

    def _apply_theme(self, mode: str) -> None:
        if mode == "light":
            setTheme(Theme.LIGHT)
        elif mode == "auto":
            setTheme(Theme.AUTO)
        else:
            setTheme(Theme.DARK)

    def _on_theme_changed(self, mode: str) -> None:
        self._apply_theme(mode)
        self.dashboard_page.refresh_theme()
        self.profit_page.refresh_theme()
        self.queue_page.refresh_theme()
        self.log_page.refresh_theme()
        self.settings_page.refresh_theme()

    def _show_toast(self, level: str, title: str, content: str) -> None:
        fn_map = {
            "success": InfoBar.success,
            "warning": InfoBar.warning,
            "error": InfoBar.error,
            "info": InfoBar.info,
        }
        fn = fn_map.get(level, InfoBar.info)
        fn(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000 if level in ("warning", "error") else 2800,
            parent=self,
        )

    def _center_on_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + (geo.height() - self.height()) // 2
        self.move(max(geo.x(), x), max(geo.y(), y))

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def _quit_app(self) -> None:
        self._force_quit = True
        if self.state.is_running:
            self.state.stop_maa_task()
        self.tray_icon.hide()
        QApplication.quit()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._force_quit and bool(self.state.gui_settings.get("minimize_to_tray", True)):
            event.ignore()
            self.hide()
            self.tray_icon.showMessage(
                "DeltaForceMaa 已最小化到托盘",
                "后台任务将继续运行，点击托盘图标可随时恢复窗口。",
                self.app_icon,
                2500,
            )
            return
        if self.state.is_running:
            self.state.stop_maa_task()
        self.tray_icon.hide()
        super().closeEvent(event)
