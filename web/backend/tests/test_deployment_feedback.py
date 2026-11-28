"""Regression for a deployment silently dropped behind a periodic status refresh."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
import launcher
from launcher import ServerConsole
from server_setup import DeploymentProgress
from deployment.config import DeploymentConfig
from deployment.installer import STEPS
from deployment.service import UninstallResult


def test_readiness_progress_keeps_completed_steps_and_shows_error_once():
    app = QApplication.instance() or QApplication([])
    dialog = DeploymentProgress()
    for step, _ in STEPS[:-1]:
        dialog.update_step(step, "complete", "")
    dialog.update_step("verify", "pending", "")
    dialog.finish({"ok": False, "log_path": "startup-probes.log"})
    assert dialog.meter.value() == 6 and not dialog.recheck_button.isHidden()
    dialog.begin_recheck()
    dialog.update_step("verify", "failed", "唯一错误详情")
    dialog.finish(error="唯一错误详情")
    assert dialog.meter.value() == 6
    assert dialog.detail.toPlainText().count("唯一错误详情") == 1
    dialog.close()
    app.processEvents()


def test_accepted_wizard_submits_deployment_and_shows_result(tmp_path, monkeypatch):
    """Exercise setup() itself, including the acceptance enum and task handoff."""
    app = QApplication.instance() or QApplication([])
    called = threading.Event()
    class Manager:
        home = tmp_path
        def status(self): return {"config": None, "addresses": [], "checked_at": "test"}
        def deploy(self, *args, progress):
            progress("environment", "running", "test")
            called.set()
            return {"local_url": "http://127.0.0.1:8000", "message": "Web Center 已成功启动"}
    class Wizard:
        config, deploy_mode, username, password, database_admin = None, "new", "admin", "Pass1234", None
        def __init__(self, *args): pass
        def exec(self): return QDialog.DialogCode.Accepted
        def clear_secrets(self): pass
    monkeypatch.setattr(launcher, "SetupWizard", Wizard)
    window = ServerConsole(Manager())
    try:
        deadline = time.monotonic() + 3
        while window.status_pending and time.monotonic() < deadline:
            app.processEvents()
        window.setup()
        while (not called.is_set() or window.active_task) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert called.is_set()
        assert window.deployment_dialog.heading.text() == "Web Center 已成功启动"
        assert window.deployment_dialog.return_button.isEnabled()
        assert window.deployment_dialog.url == "http://127.0.0.1:8000"
    finally:
        window.pool.shutdown(wait=True)
        window.timer.stop()
        window.active_task = None
        window.close()
        app.processEvents()


def test_deployment_is_not_dropped_when_status_refresh_is_running(tmp_path):
    app = QApplication.instance() or QApplication([])
    release = threading.Event()
    called = threading.Event()
    class Manager:
        home = tmp_path
        def status(self):
            release.wait(4)
            return {"config": None, "addresses": [], "checked_at": "test"}
    window = ServerConsole(Manager())
    try:
        assert window.status_pending and window.active_task is None
        assert window.submit("deploy", lambda: called.set() or "deployment completed")
        assert not window.submit("deploy", lambda: called.set()), "duplicate deployment must be rejected"
        assert window.active_task == "deploy"
        release.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not called.is_set():
            app.processEvents()
            time.sleep(0.01)
        assert called.is_set(), "deployment was silently dropped by the shared busy flag"
    finally:
        release.set()
        window.pool.shutdown(wait=True)
        window.timer.stop()
        window.active_task = None
        window.close()
        app.processEvents()


def test_slow_source_console_refresh_keeps_clicks_and_queues_maintenance_once(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    entered = threading.Event()
    release = threading.Event()
    opened = []
    operations = []
    config = DeploymentConfig(install_root=tmp_path, data_root=tmp_path / "data", db_password="test-only-password")
    snapshot = {"config": config, "addresses": [], "checked_at": "test", "service": {"state": "stopped", "owned": True},
                "web": False, "database": {}, "backup": {}, "urls": [], "disk": "1 GB", "postgres_service": "",
                "preflight": {}, "public": "", "readiness": "本安装的 Windows 服务未确认运行。"}

    class Manager:
        home = tmp_path
        reads = 0

        def status(self):
            self.reads += 1
            if self.reads == 2:
                entered.set()
                release.wait(5)
            return snapshot

        def start(self):
            operations.append("start")
            return "started"

    monkeypatch.setattr(launcher.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    manager = Manager()
    window = ServerConsole(manager)
    window.show()
    start = window.operation_buttons["start"]
    open_web = window.operation_buttons["open"]
    try:
        for _ in range(100):
            if start.isEnabled():
                break
            QTest.qWait(10)
        assert start.isEnabled()
        window.timer.start(30)
        for _ in range(100):
            if entered.is_set():
                break
            QTest.qWait(10)
        assert entered.is_set()
        for _ in range(3):
            QTest.qWait(40)
            assert start.isEnabled() and open_web.isEnabled()
            QTest.mouseClick(open_web, Qt.MouseButton.LeftButton)
        assert manager.reads == 2
        assert opened == [config.local_url] * 3

        QTest.mouseClick(start, Qt.MouseButton.LeftButton)
        assert window.active_task == "start"
        assert "操作已接受" in window.statusBar().currentMessage()
        assert not start.isEnabled() and open_web.isEnabled()
        QTest.mouseClick(start, Qt.MouseButton.LeftButton)
        assert not operations
        release.set()
        for _ in range(100):
            if window.active_task is None:
                break
            QTest.qWait(10)
        assert operations == ["start"]
        assert start.isEnabled()
        window.show_status({**snapshot, "service": {"state": "running", "owned": True},
                            "web": True, "database": {"connected": True}, "urls": ["http://192.168.1.5:8000"]})
        assert not start.isEnabled() and window.operation_buttons["stop"].isEnabled()
        window.copy_url(local=True)
        assert app.clipboard().text() == config.local_url
        window.copy_url(lan=True)
        assert app.clipboard().text() == "http://192.168.1.5:8000"
        window.failed("status", "访问被拒绝")
        assert window.current is None and not open_web.isEnabled()
        assert not window.operation_buttons["stop"].isEnabled()
        assert window.web_card.value.text() == "无法检查"
    finally:
        window.timer.stop()
        release.set()
        window.pool.shutdown(wait=True)
        window.active_task = None
        window.close()
        app.processEvents()


def test_archive_failure_dialog_accepts_retry_without_another_uninstall(tmp_path):
    app = QApplication.instance() or QApplication([])
    retried = threading.Event()

    class Manager:
        def status(self):
            return {"config": None, "addresses": [], "checked_at": "test"}

        def retry_archive(self):
            retried.set()
            return UninstallResult("服务已移除，数据已归档。", archived=True)

    window = ServerConsole(Manager())
    window.current = DeploymentConfig(install_root=tmp_path, data_root=tmp_path / "data", db_password="test-only-password")
    window.active_task = "uninstall"
    clicked = []

    def press_retry():
        dialog = app.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            retry = next((button for button in dialog.buttons() if button.text() == "重试归档"), None)
            if retry:
                clicked.append(dialog.text())
                retry.click()
                return
            dialog.reject()

    dialog_timer = QTimer(window)
    dialog_timer.timeout.connect(press_retry)
    dialog_timer.start(20)
    try:
        window.finished("uninstall", UninstallResult("服务已移除，数据仍在原处。", archive_pending=True))
        for _ in range(100):
            if window.active_task is None:
                break
            QTest.qWait(10)
        assert clicked == ["服务已移除，数据仍在原处。"]
        assert retried.is_set() and window.data_archived
    finally:
        dialog_timer.stop()
        window.timer.stop()
        window.pool.shutdown(wait=True)
        window.active_task = None
        window.close()
        app.processEvents()
