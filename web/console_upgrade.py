"""The local-upgrade page of the one Web Center console."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLineEdit, QMessageBox, QPlainTextEdit, QVBoxLayout, QWidget

from console_network import card, note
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
        self.archive_label = note("请选择负责人认可的升级包，并输入随包发布的 SHA-256。")
        self.archive_label.setTextFormat(Qt.TextFormat.PlainText)
        package.addWidget(self.archive_label)
        self.checksum = QLineEdit()
        self.checksum.setMaxLength(64)
        self.checksum.setPlaceholderText("64 位 ZIP SHA-256")
        self.checksum.textChanged.connect(self.reset_selection)
        package.addWidget(self.checksum)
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
        path = QFileDialog.getExistingDirectory(self, "选择已安装的旧试用版程序目录")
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
        self.installed.setText(f"{current.get('version', '程序状态待接续')}\n构建 {current.get('source_commit', '—')}\n"
                               f"数据库结构 {revision}\n{self.home}")
        self.record = status.get("upgrade") or {}
        self.progress.setText(self.record.get("detail", "暂无待处理升级。"))
        self.history.setPlainText("\n\n".join(
            f"{row['updated_at'][:19].replace('T', ' ')}  {row['target']['version']}\n{row.get('detail', '')}"
            for row in status.get("upgrade_history", [])) or "暂无本地升级记录。")
        self.update_controls()

    def choose_zip(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择完整 Web Center ZIP", filter="完整 ZIP (*.zip)")
        if path:
            self.archive = Path(path)
            self.archive_label.setText(str(self.archive))
            self.reset_selection()

    def reset_selection(self):
        self.selection = None
        self.result.clear()
        self.update_controls()

    def preview(self):
        home, path, digest = self.home, self.archive, self.checksum.text().strip().lower()
        self.window.submit("upgrade_preview", lambda: upgrade_handoff.preview(home, path, digest))

    def reviewed(self, selection):
        self.selection = selection
        target = selection["target"]
        self.result.setText(f"已核验 {target['version']}\n构建 {target['source_commit']}\n"
                            f"数据库结构 {target['upgrade']['alembic']}")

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
        self.pick_home.setEnabled(ready)
        self.pick_zip.setEnabled(ready and not blocked and self.home is not None)
        self.checksum.setEnabled(ready and not blocked)
        self.verify_button.setEnabled(ready and not blocked and self.home is not None and self.archive is not None
                                      and len(self.checksum.text().strip()) == 64)
        self.upgrade_button.setEnabled(ready and not blocked and self.selection is not None)
        self.resume.setVisible(blocked)
        self.resume.setEnabled(ready and blocked)
        self.rollback.setVisible(pending)
        self.rollback.setEnabled(ready and pending)
