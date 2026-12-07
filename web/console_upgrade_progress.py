"""One-time progress window that runs from the protected staged package."""
import json
from pathlib import Path
import subprocess
import sys

import psutil
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFileDialog, QLabel, QPushButton, QVBoxLayout, QWidget

from console_dialogs import QMessageBox
from deployment.backup_files import safe_path
from deployment.config import DeploymentConfig, atomic_write
from deployment.upgrade_diagnostics import export_report
from deployment.upgrade_handoff import paths, status
from deployment.upgrade_package import LEGACY, PRODUCT_EXE


PHASES = {
    "prepared": "升级交接中",
    "quiescing": "正在停止后台并准备完整备份",
    "replacing": "正在更新程序",
    "migrating": "正在更新数据库",
    "verifying": "正在检查新版程序和业务数据",
    "reverting": "正在恢复原程序和数据",
    "rollback_release": "正在恢复原服务",
}


def save_diagnostics(parent, home):
    name, _ = QFileDialog.getSaveFileName(parent, "保存脱敏诊断", "Web中心诊断.json", "诊断报告 (*.json)",
                                         options=QFileDialog.DontUseNativeDialog)
    if not name:
        return
    try:
        message = export_report(home, Path(name))
    except (OSError, ValueError, RuntimeError):
        QMessageBox.warning(parent, "诊断未保存", "请选择本系统目录之外可写的新文件名。")
    else:
        QMessageBox.information(parent, "诊断已保存", message)


class UpgradeProgress(QWidget):
    def __init__(self, home, view):
        super().__init__()
        self.home = home
        self.config = DeploymentConfig.load(home)
        record = status(self.config)
        self.work = paths(self.config, record)
        if view.parent != self.work or safe_path(view).st_size > 16384:
            raise RuntimeError("升级窗口与当前安装不匹配。")
        self.request = json.loads(view.read_text("utf-8"))
        if self.request["token"] != record["token"] or view.name != f"progress-{self.request['nonce']}.json":
            raise RuntimeError("升级窗口与当前升级不匹配。")
        if getattr(sys, "frozen", False) and Path(sys.executable) != self.work / "target" / PRODUCT_EXE:
            raise RuntimeError("升级窗口未从独立的保护目录打开。")
        self.view = view
        self.setWindowTitle("Web 中心升级")
        self.resize(510, 265)
        layout = QVBoxLayout(self)
        self.title = QLabel("正在交接升级")
        self.title.setStyleSheet("font-size:22px; font-weight:600")
        layout.addWidget(self.title)
        self.message = QLabel("升级期间网页访问可能暂停。系统会保留完整安全备份。")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        layout.addStretch()
        self.open_button = QPushButton("打开控制台")
        self.open_button.clicked.connect(self.open_console)
        self.open_button.setEnabled(False)
        layout.addWidget(self.open_button)
        self.export = QPushButton("导出脱敏诊断")
        self.export.clicked.connect(lambda: save_diagnostics(self, self.home))
        layout.addWidget(self.export)
        close = QPushButton("关闭窗口")
        close.clicked.connect(self.close)
        layout.addWidget(close)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(450)
        self.record = record

    def confirm_visible(self):
        atomic_write(self.view.with_suffix(".visible"), "visible", durable=True)

    def worker_active(self):
        try:
            process = psutil.Process(self.request["worker_pid"])
            return process.create_time() == self.request["worker_created"] and process.is_running()
        except psutil.NoSuchProcess:
            return False
        except psutil.Error:
            return True

    def refresh(self):
        try:
            self.record = status(self.config)
        except (OSError, RuntimeError, ValueError):
            self.title.setText("暂时无法读取升级进度")
            return
        if self.record.get("token") != self.request["token"]:
            self.title.setText("此升级窗口已过期")
            self.open_button.setEnabled(True)
            self.timer.stop()
            return
        phase = self.record["phase"]
        if self.worker_active():
            self.title.setText(PHASES.get(phase, "正在完成升级处理"))
            return
        if phase == "committed":
            title, action = "升级成功", "打开新版控制台"
        elif phase == "rolled_back" and self.record.get("service_pending"):
            title, action = "原数据已恢复，服务待接续", "打开控制台接续"
        elif phase == "rolled_back":
            title, action = "升级已结束，原系统已保留", "打开控制台"
        elif phase == "prepared":
            title, action = "升级未开始，原程序和数据尚未变更", "打开控制台接续"
        else:
            title, action = "升级未完成，需要接续处理", "打开控制台接续"
        self.title.setText(title)
        detail = self.record.get("detail", "")
        failure = self.record.get("failure", "")
        self.message.setText("\n".join(dict.fromkeys(filter(None, (detail, failure, "需要协助时可导出脱敏诊断。")))))
        self.open_button.setText(action)
        self.open_button.setEnabled(True)
        self.timer.stop()

    def open_console(self):
        phase = self.record.get("phase")
        installed = self.home / PRODUCT_EXE
        use_installed = phase == "committed" or (phase == "rolled_back" and not self.record.get("service_pending"))
        if phase == "rolled_back" and self.record.get("source", {}).get("source_commit") == LEGACY:
            use_installed = False
        if getattr(sys, "frozen", False):
            command = [str(installed)] if use_installed else [sys.executable]
        else:
            command = [sys.executable, str(Path(__file__).with_name("launcher.py"))]
        arguments = ["--home", str(self.home)] + ([] if use_installed else ["--first-upgrade"])
        try:
            subprocess.Popen([*command, *arguments], cwd=self.home, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            QMessageBox.warning(self, "控制台未打开", "请保留当前结果，并导出诊断交给维护人员。")
            return
        self.close()
