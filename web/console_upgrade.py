"""The local-upgrade page of the one Web Center console."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QPushButton, QPlainTextEdit, QVBoxLayout, QWidget

from console_dialogs import QMessageBox
from console_network import card, note
from console_upgrade_progress import PHASES
from branding import display_version
from deployment import upgrade_handoff
from deployment.config import DeploymentConfig
from deployment.startup_state import UPGRADE_TERMINAL


class UpgradePage(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.home = None
        self.archive = None
        self.selection = None
        self.record = {}
        self.first = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 0)
        identity = card(layout, "当前安装")
        self.installed = note("等待检查安装信息。")
        self.installed.setTextFormat(Qt.TextFormat.PlainText)
        identity.addWidget(self.installed)
        self.pick_home = window.button("选择现有安装目录", self.choose_home)
        self.pick_home.hide()
        identity.addWidget(self.pick_home)
        package = card(layout, "本地完整升级包")
        self.pick_zip = window.button("选择 ZIP", self.choose_zip)
        package.addWidget(self.pick_zip)
        self.archive_label = note("请选择负责人分发的完整升级包。系统会自动检查。")
        self.archive_label.setTextFormat(Qt.TextFormat.PlainText)
        package.addWidget(self.archive_label)
        actions = QHBoxLayout()
        self.verify_button = window.button("核验升级包", self.preview)
        self.upgrade_button = window.button("开始升级", self.confirm, "primary")
        actions.addWidget(self.verify_button)
        actions.addWidget(self.upgrade_button)
        actions.addStretch()
        package.addLayout(actions)
        self.result = note("")
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        package.addWidget(self.result)
        progress = card(layout, "升级进度与接续")
        self.progress = note("暂无待处理升级。")
        self.progress.setTextFormat(Qt.TextFormat.PlainText)
        progress.addWidget(self.progress)
        self.resume = window.button("接续处理", self.resume_upgrade, "primary")
        progress.addWidget(self.resume)
        self.rollback = window.button("回退待处理升级", self.confirm_rollback, "danger")
        progress.addWidget(self.rollback)
        self.close_old = window.button("核对并处理旧升级记录", self.confirm_close_old, "primary")
        progress.addWidget(self.close_old)
        details = QPushButton("技术详情")
        details.setCheckable(True)
        progress.addWidget(details)
        self.technical = note("")
        self.technical.setTextFormat(Qt.TextFormat.PlainText)
        self.technical.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.technical.hide()
        details.toggled.connect(self.technical.setVisible)
        progress.addWidget(self.technical)
        history = card(layout, "历史升级记录")
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMaximumHeight(120)
        history.addWidget(self.history)
        layout.addStretch()

    def set_first_upgrade(self):
        self.first = True
        self.pick_home.show()
        self.installed.setText("首次安全接续。请选择旧试用版实际安装目录。")
        self.update_controls()

    def choose_home(self):
        path = QFileDialog.getExistingDirectory(self, "选择已安装的旧试用版程序目录",
                                                options=QFileDialog.ShowDirsOnly | QFileDialog.DontUseNativeDialog)
        if path:
            home = Path(path)
            self.window.submit("upgrade_first_status", lambda: self.load_installation(home))

    @staticmethod
    def load_installation(home):
        config = DeploymentConfig.load(home)
        from deployment.upgrade_package import installed_manifest
        record = upgrade_handoff.status(config)
        try:
            manifest, _ = installed_manifest(home, legacy=True)
        except (OSError, ValueError, RuntimeError):
            if not record:
                raise
            manifest = {}
        if record.get("phase") in UPGRADE_TERMINAL and not record.get("service_pending"):
            try:
                upgrade_handoff.cleanup_finished(home)
            except (OSError, RuntimeError):
                # An exiting worker may still hold the lock. The next opening can retry.
                pass
        return {"config": config, "installed": manifest, "upgrade": record,
                "upgrade_history": upgrade_handoff.history(config)}

    def render(self, status):
        config = status.get("config")
        if not config:
            self.update_controls()
            return
        if self.home != config.install_root:
            self.reset_selection()
        self.home = config.install_root
        current = status.get("installed") or {}
        revision = status.get("database", {}).get("revision") or current.get("upgrade", {}).get("alembic", "待核验")
        self.installed.setText(self.display_version(current))
        self.record = status.get("upgrade") or {}
        self.status_technical = f"构建 {current.get('source_commit', '—')}\n数据库结构 {revision}\n{self.home}"
        self.technical.setText(self.status_technical)
        phase = self.record.get("phase")
        if upgrade_handoff.is_legacy_incident(self.record):
            self.progress.setText("检测到上次旧版升级未完成。请先核对原系统并处理旧记录。")
        elif phase in UPGRADE_TERMINAL:
            self.progress.setText(self.record.get("detail", "升级处理已结束。"))
        elif phase:
            self.progress.setText(self.record.get("failure") or PHASES.get(phase, "请接续上次升级。"))
        else:
            self.progress.setText("暂无待处理升级。")
        self.history.setPlainText("\n\n".join(
            f"{row['updated_at'][:19].replace('T', ' ')}  {self.display_version(row['target'])}\n{row.get('detail', '')}"
            for row in status.get("upgrade_history", [])) or "暂无本地升级记录。")
        self.update_controls()

    def choose_zip(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择完整升级包", filter="完整 ZIP (*.zip)",
                                             options=QFileDialog.DontUseNativeDialog)
        if path:
            self.archive = Path(path)
            self.archive_label.setText(str(self.archive))
            self.reset_selection()
            self.preview()

    def reset_selection(self):
        self.selection = None
        self.result.clear()
        self.update_controls()

    def preview(self):
        home, path = self.home, self.archive
        self.result.setText("正在检查升级包…")
        self.window.submit("upgrade_preview", lambda: upgrade_handoff.preview(home, path))

    @staticmethod
    def display_version(build):
        return display_version(build.get("version") or "程序状态待接续")

    def reviewed(self, selection):
        self.selection = selection
        target = selection["target"]
        self.result.setText(f"可升级到 {self.display_version(target)}。账号、数据和系统设置会保留。")
        self.technical.setText(f"{self.status_technical}\n目标构建 {target['source_commit']}\n"
                               f"目标数据库结构 {target['upgrade']['alembic']}\n"
                               f"ZIP SHA-256 {selection['zip_sha256']}")

    def confirm(self):
        if QMessageBox.question(self, "确认本地升级",
                "升级会暂停其他用户访问，自动创建完整安全备份，并关闭本控制台以更新程序。现在开始？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        home, archive, selection = self.home, self.archive, self.selection
        def run():
            upgrade_handoff.prepare(home, archive, selection)
            return upgrade_handoff.handoff(home)
        self.window.submit("upgrade_handoff", run)

    def resume_upgrade(self):
        home = self.home
        self.window.submit("upgrade_handoff", lambda: upgrade_handoff.handoff(home))

    def confirm_close_old(self):
        if QMessageBox.question(self, "核对旧升级记录",
                                "系统会检查旧升级是否已经变更程序或数据。确认无变更后结束旧记录，原服务继续运行。") == QMessageBox.Yes:
            home = self.home
            self.window.submit("upgrade_legacy_close", lambda: upgrade_handoff.close_legacy_incident(home))

    def confirm_rollback(self):
        if QMessageBox.question(self, "确认回退",
                "处理尚未完成的升级，恢复已经保存的原程序及原数据？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            home = self.home
            self.window.submit("upgrade_handoff", lambda: upgrade_handoff.handoff(home, rollback=True))

    def update_controls(self):
        ready = not self.window.active_task and not self.window.wizard_open
        pending = bool(self.record and self.record.get("phase") not in UPGRADE_TERMINAL)
        needs_service = bool(self.record.get("service_pending"))
        blocked = pending or needs_service
        current_worker = self.record.get("handoff_protocol") == 2
        old_incident = upgrade_handoff.is_legacy_incident(self.record)
        self.pick_home.setEnabled(ready)
        self.pick_zip.setEnabled(ready and not blocked and self.home is not None)
        self.verify_button.setEnabled(ready and not blocked and self.home is not None and self.archive is not None)
        self.upgrade_button.setEnabled(ready and not blocked and self.selection is not None)
        self.resume.setVisible(blocked and current_worker)
        self.resume.setEnabled(ready and blocked and current_worker)
        self.rollback.setVisible(pending and current_worker)
        self.rollback.setEnabled(ready and pending and current_worker)
        self.close_old.setVisible(old_incident)
        self.close_old.setEnabled(ready and old_incident)
