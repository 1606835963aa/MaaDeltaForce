from __future__ import annotations

import os
import webbrowser
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBoxBase,
    PlainTextEdit,
    ProgressBar,
    PushButton,
    SubtitleLabel,
)

from agent.craft_service import PROJECT_ROOT
from agent.feedback import (
    FEEDBACK_CATEGORIES,
    FeedbackBundleResult,
    FeedbackSubmitResult,
    build_feedback_bundle,
    build_github_issue_url,
    submit_feedback_online,
)
from agent.updater import format_bytes
from gui.state import AppState
from gui.theme import surface_palette


class FeedbackSubmitWorker(QThread):
    succeeded = Signal(object)  # FeedbackSubmitResult
    failed = Signal(str)

    def __init__(
        self,
        *,
        category: str,
        title: str,
        description: str,
        contact: str,
        include_diagnostics: bool,
        gui_log_lines: list[str],
        env_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.category = category
        self.title = title
        self.description = description
        self.contact = contact
        self.include_diagnostics = include_diagnostics
        self.gui_log_lines = gui_log_lines
        self.env_name = env_name

    def run(self) -> None:
        bundle: FeedbackBundleResult | None = None
        try:
            if self.include_diagnostics:
                bundle = build_feedback_bundle(
                    category=self.category,
                    title=self.title,
                    description=self.description,
                    contact=self.contact,
                    gui_log_lines=self.gui_log_lines,
                    include_maafw_log=True,
                    env_name=self.env_name,
                )
            res = submit_feedback_online(
                category=self.category,
                title=self.title,
                description=self.description,
                contact=self.contact,
                bundle=bundle,
            )
            self.succeeded.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if bundle is not None:
                try:
                    bundle.zip_path.unlink(missing_ok=True)
                except Exception:
                    pass


class FeedbackDialog(MessageBoxBase):
    """Fluent 问题反馈与脱敏日志上报弹窗。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._worker: FeedbackSubmitWorker | None = None
        self._submitting = False

        pal = surface_palette()

        self.title_lbl = SubtitleLabel("反馈问题 / 诊断上报", self)
        self.sub_lbl = CaptionLabel(
            f"当前版本 v{self.state.current_version} · 填写问题描述即可一键提交，无需 GitHub 账号",
            self,
        )
        self.sub_lbl.setStyleSheet(f"color: {pal['muted']};")

        # 分类 + 标题同行
        row_top = QHBoxLayout()
        row_top.setSpacing(10)
        self.combo_cat = ComboBox(self)
        for _key, label in FEEDBACK_CATEGORIES:
            self.combo_cat.addItem(label)
        self.combo_cat.setFixedWidth(185)

        self.edit_title = LineEdit(self)
        self.edit_title.setPlaceholderText("请简要概括问题（例如：技术中心滑动未找到目标物品）")
        row_top.addWidget(self.combo_cat)
        row_top.addWidget(self.edit_title, 1)

        # 详细描述
        self.edit_desc = PlainTextEdit(self)
        self.edit_desc.setPlaceholderText(
            "请描述具体现象、复现步骤或期望效果（可留空仅填标题，但越详细越容易快速定位）..."
        )
        self.edit_desc.setMinimumHeight(120)
        self.edit_desc.setMaximumHeight(165)

        # 联系方式（可选）
        self.edit_contact = LineEdit(self)
        self.edit_contact.setPlaceholderText("联系方式（选填，如微信 / QQ / 邮箱 / GitHub 昵称，便于同步修复进度）")

        # 附件勾选区（单勾选框，自动打包全链路摘要、运行记录、外壳日志、打码截图与脱敏配置）
        self.chk_diagnostics = CheckBox("附带脱敏诊断包（含全链路摘要、运行记录、外壳日志、打码截图与脱敏配置，推荐）", self)
        self.chk_diagnostics.setChecked(True)

        self.privacy_lbl = CaptionLabel(
            "隐私保护：上传前自动抹除游戏 CN-UID 水印、游戏聊天、系统用户名、本机路径与 Webhook 密钥，绝不上传云游戏登录态缓存。",
            self,
        )
        self.privacy_lbl.setWordWrap(True)
        self.privacy_lbl.setStyleSheet("color: #34D399;")

        # 提交进度区
        self.progress_box = QWidget(self)
        p_lay = QVBoxLayout(self.progress_box)
        p_lay.setContentsMargins(0, 2, 0, 0)
        p_lay.setSpacing(4)
        self.status_lbl = BodyLabel("", self.progress_box)
        self.progress_bar = ProgressBar(self.progress_box)
        self.progress_bar.setRange(0, 0)
        p_lay.addWidget(self.status_lbl)
        p_lay.addWidget(self.progress_bar)
        self.progress_box.hide()

        # 备选操作行：本地导出脱敏包 / 前往 GitHub Issue
        alt_row = QHBoxLayout()
        alt_row.setContentsMargins(0, 2, 0, 0)
        alt_row.setSpacing(8)
        self.btn_export_zip = PushButton(FluentIcon.SAVE, "仅导出脱敏诊断包", self)
        self.btn_github = PushButton(FluentIcon.GLOBE, "前往 GitHub 提 Issue", self)
        self.btn_export_zip.clicked.connect(self._on_export_zip)
        self.btn_github.clicked.connect(self._on_open_github)
        alt_row.addWidget(self.btn_export_zip)
        alt_row.addWidget(self.btn_github)
        alt_row.addStretch(1)

        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.sub_lbl)
        self.viewLayout.addLayout(row_top)
        self.viewLayout.addWidget(self.edit_desc)
        self.viewLayout.addWidget(self.edit_contact)
        self.viewLayout.addWidget(self.chk_diagnostics)
        self.viewLayout.addWidget(self.privacy_lbl)
        self.viewLayout.addWidget(self.progress_box)
        self.viewLayout.addLayout(alt_row)

        self.yesButton.setText("立即提交反馈")
        self.cancelButton.setText("关闭")
        self.widget.setMinimumWidth(560)

        try:
            self.yesButton.clicked.disconnect()
        except Exception:
            pass
        self.yesButton.clicked.connect(self._on_submit_clicked)

    def _selected_category_key(self) -> str:
        idx = max(0, min(self.combo_cat.currentIndex(), len(FEEDBACK_CATEGORIES) - 1))
        return FEEDBACK_CATEGORIES[idx][0]

    def _on_submit_clicked(self) -> None:
        if self._submitting:
            return
        title = self.edit_title.text().strip()
        desc = self.edit_desc.toPlainText().strip()
        if not title and not desc:
            InfoBar.warning(
                title="请填写反馈内容",
                content="请至少输入问题标题或详细描述后再提交。",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2500,
                parent=self,
            )
            return

        self._submitting = True
        self.yesButton.setEnabled(False)
        self.yesButton.setText("正在脱敏并上传...")
        self.btn_export_zip.setEnabled(False)
        self.progress_box.show()
        self.progress_bar.setRange(0, 0)
        self.status_lbl.setText("正在脱敏打包日志并上传，请稍候...")

        env_name = str(self.state.gui_settings.get("env", "prod"))
        worker = FeedbackSubmitWorker(
            category=self._selected_category_key(),
            title=title,
            description=desc,
            contact=self.edit_contact.text().strip(),
            include_diagnostics=self.chk_diagnostics.isChecked(),
            gui_log_lines=self.state.get_raw_log_history(),
            env_name=env_name,
            parent=self,
        )
        worker.succeeded.connect(self._on_submit_ok)
        worker.failed.connect(self._on_submit_err)
        self._worker = worker
        worker.start()

    def _on_submit_ok(self, res: FeedbackSubmitResult) -> None:
        self._submitting = False
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.status_lbl.setText(f"✓ 提交成功！反馈单号：{res.feedback_id}")
        self.state.toast_requested.emit(
            "success",
            "反馈已提交",
            f"感谢反馈！单号：{res.feedback_id}" + ("（已附带脱敏诊断包）" if res.has_attachment else ""),
        )
        self.accept()

    def _on_submit_err(self, err: str) -> None:
        self._submitting = False
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_lbl.setText(f"提交失败：{err}")
        self.yesButton.setEnabled(True)
        self.yesButton.setText("重试提交")
        self.btn_export_zip.setEnabled(True)

    def _on_export_zip(self) -> None:
        default_name = f"maadf_feedback_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出脱敏诊断包",
            str(PROJECT_ROOT / default_name),
            "ZIP 压缩包 (*.zip)",
        )
        if not path:
            return
        try:
            env_name = str(self.state.gui_settings.get("env", "prod"))
            res = build_feedback_bundle(
                category=self._selected_category_key(),
                title=self.edit_title.text().strip() or "离线诊断包",
                description=self.edit_desc.toPlainText().strip(),
                contact=self.edit_contact.text().strip(),
                gui_log_lines=self.state.get_raw_log_history() if self.chk_diagnostics.isChecked() else None,
                include_maafw_log=self.chk_diagnostics.isChecked(),
                include_screenshots=self.chk_diagnostics.isChecked(),
                env_name=env_name,
                output_path=Path(path),
            )
            self.state.toast_requested.emit(
                "success",
                "已导出脱敏诊断包",
                f"{res.zip_path.name}（{format_bytes(res.size_bytes)}，共 {len(res.included_files)} 个文件）",
            )
            try:
                os.startfile(str(res.zip_path.parent))
            except Exception:
                pass
        except Exception as exc:
            self.state.toast_requested.emit("error", "导出失败", str(exc))

    def _on_open_github(self) -> None:
        url = build_github_issue_url(
            category=self._selected_category_key(),
            title=self.edit_title.text().strip(),
            description=self.edit_desc.toPlainText().strip(),
        )
        webbrowser.open(url)
