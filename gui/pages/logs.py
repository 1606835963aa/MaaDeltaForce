from __future__ import annotations

import html
import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    CheckBox,
    FluentIcon,
    PushButton,
    SearchLineEdit,
    TextEdit,
    TitleLabel,
)

from agent.craft_service import PROJECT_ROOT
from gui.state import AppState
from gui.theme import surface_palette


class LogPage(QWidget):
    """独立运行日志控制台页面（终端风格 + 关键词过滤 + 导出）。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.setObjectName("logPage")
        self._all_lines: list[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 24)
        layout.setSpacing(14)

        # Top Bar
        top = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(TitleLabel("运行日志终端", self))
        self.sub_lbl = CaptionLabel("实时接收 MaaFramework 任务与云游戏控制器标准输出", self)
        title_col.addWidget(self.sub_lbl)
        top.addLayout(title_col, 1)

        self.btn_open_dir = PushButton(FluentIcon.FOLDER, "打开日志目录", self)
        self.btn_export = PushButton(FluentIcon.SAVE, "导出日志", self)
        self.btn_clear = PushButton(FluentIcon.DELETE, "清空", self)
        top.addWidget(self.btn_open_dir)
        top.addWidget(self.btn_export)
        top.addWidget(self.btn_clear)
        layout.addLayout(top)

        # Filter bar
        bar = QHBoxLayout()
        bar.setSpacing(12)
        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText("按关键词过滤日志（如 满仓 / 工作台 / 一键补齐 / ProfitPlan）...")
        self.chk_autoscroll = CheckBox("自动滚动到底部", self)
        self.chk_autoscroll.setChecked(True)
        bar.addWidget(self.search_edit, 1)
        bar.addWidget(self.chk_autoscroll)
        layout.addLayout(bar)

        # Terminal Card
        term_card = CardWidget(self)
        tc_layout = QVBoxLayout(term_card)
        tc_layout.setContentsMargins(12, 12, 12, 12)

        self.viewer = TextEdit(term_card)
        self.viewer.setReadOnly(True)
        font = QFont()
        font.setFamilies(["Consolas", "Microsoft YaHei UI", "Segoe UI Emoji"])
        font.setPointSize(10)
        self.viewer.setFont(font)
        tc_layout.addWidget(self.viewer)
        layout.addWidget(term_card, 1)

        self._connect_signals()
        self.refresh_theme()

    def _connect_signals(self) -> None:
        self.state.log_received.connect(self._on_log)
        self.search_edit.textChanged.connect(self._rerender)
        self.btn_clear.clicked.connect(self._on_clear)
        self.btn_export.clicked.connect(self._on_export)
        self.btn_open_dir.clicked.connect(self._on_open_dir)

    def refresh_theme(self) -> None:
        pal = surface_palette()
        self.sub_lbl.setStyleSheet(f"color: {pal['muted']};")
        self.viewer.setStyleSheet(
            f"QTextEdit {{ background-color: {pal['log_bg']}; color: {pal['log_fg']}; "
            "border: none; border-radius: 6px; padding: 10px; line-height: 1.45; }}"
        )

    def _format_html(self, line: str) -> str:
        ts = datetime.now().strftime("%H:%M:%S")
        escaped = html.escape(line)
        color = "#E5E7EB"
        if "⚠️" in line or "满仓" in line or "跳过" in line:
            color = "#FBBF24"
        elif "❌" in line or "失败" in line or "Error" in line or "Exception" in line:
            color = "#F87171"
        elif "成功" in line or "开始制造" in line or "succeeded=True" in line:
            color = "#34D399"
        elif "[ProfitPlan]" in line:
            color = "#38BDF8"
        elif "═══" in line:
            color = "#A78BFA"
        return f'<span style="color:#64748B;">[{ts}]</span> <span style="color:{color};">{escaped}</span>'

    def _on_log(self, line: str) -> None:
        self._all_lines.append(line)
        if len(self._all_lines) > 2000:
            self._all_lines = self._all_lines[-1500:]
        kw = self.search_edit.text().strip().lower()
        if not kw or kw in line.lower():
            self.viewer.append(self._format_html(line))
            if self.chk_autoscroll.isChecked():
                bar = self.viewer.verticalScrollBar()
                bar.setValue(bar.maximum())

    def _rerender(self) -> None:
        kw = self.search_edit.text().strip().lower()
        self.viewer.clear()
        for line in self._all_lines:
            if not kw or kw in line.lower():
                self.viewer.append(self._format_html(line))
        if self.chk_autoscroll.isChecked():
            bar = self.viewer.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _on_clear(self) -> None:
        self._all_lines.clear()
        self.viewer.clear()

    def _on_export(self) -> None:
        default_name = f"dfauto_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        path, _ = QFileDialog.getSaveFileName(self, "导出运行日志", str(PROJECT_ROOT / default_name), "Text Files (*.txt)")
        if not path:
            return
        Path(path).write_text("\n".join(self._all_lines), encoding="utf-8")
        self.state.toast_requested.emit("success", "导出成功", f"日志已保存到 {Path(path).name}")

    def _on_open_dir(self) -> None:
        env = str(self.state.gui_settings.get("env", "prod"))
        target = PROJECT_ROOT / "debug" / env
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))
