"""Regression for a deployment silently dropped behind a periodic status refresh."""
import os
import subprocess
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import sys
import threading
import time
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
import launcher
from launcher import ServerConsole
from server_setup import DeploymentProgress
from deployment.config import DeploymentConfig
from deployment.installer import STEPS
from deployment.service import UninstallResult


def test_service_recovery_console_keeps_read_only_diagnostics_available(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    config = DeploymentConfig(tmp_path / "program", tmp_path / "data")
    window = ServerConsole(launcher.ServerManager(config.install_root), smoke=True)
    try:
        monkeypatch.setattr(window, "refresh", lambda: None)
        window.upgrade_page.set_first_upgrade()
        for index in range(5):
            item = window.nav.item(index)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
        window.active_task = "upgrade_first_status"
        window.finished("upgrade_first_status", {"config": config, "installed": {"version": "Web Center v0.9.0"},
                        "upgrade": {"phase": "rolled_back", "service_pending": True, "handoff_protocol": 2}})
        assert all(window.nav.item(index).flags() & Qt.ItemFlag.ItemIsEnabled for index in (1, 2))
        assert window.network.scan.isEnabled() and window.diagnostic_preflight.isEnabled()
        assert not window.network.apply.isEnabled() and not window.operation_buttons["start"].isEnabled()
        assert window.upgrade_page.resume.isEnabled() and "已安装 Web Center v0.9.0" in window.upgrade_page.installed.text()
    finally:
        window.exit_console()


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


@pytest.mark.parametrize("choice", ["tray", "leave", "stop", "stop_fail", "busy"])
def test_close_choices_and_stop_result(monkeypatch, choice):
    app = QApplication.instance() or QApplication([])
    calls = []

    class Manager:
        def stop(self):
            calls.append("stop")
            if choice == "stop_fail":
                raise RuntimeError("controlled failure")
            return "服务已停止"

    monkeypatch.setattr(launcher.QSystemTrayIcon, "isVisible", lambda *_: True)
    monkeypatch.setattr(launcher.QMessageBox, "question", lambda *args: QMessageBox.Yes)
    monkeypatch.setattr(launcher.QMessageBox, "warning", lambda *args: None)
    window = ServerConsole(Manager(), smoke=True)
    window.current = object()
    window.last_status = {"service": {"owned": True, "state": "running"}}
    window.update_controls()
    # No refresh against this limited test double when the simulated operation fails.
    monkeypatch.setattr(window, "refresh", lambda: None)
    window.show()
    try:
        if choice == "busy":
            window.active_task = "backup"
        else:
            def choose():
                dialog = app.activeModalWidget()
                assert dialog.defaultButton().text().startswith("收起到系统托盘")
                prefix = {"tray": "收起到", "leave": "退出控制台", "stop": "停止服务", "stop_fail": "停止服务"}[choice]
                next(button for button in dialog.buttons() if button.text().startswith(prefix)).click()
            QTimer.singleShot(0, choose)
        window.close()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and (window.active_task == "stop_exit" or choice == "leave" and not window.closing):
            QTest.qWait(20)
        assert calls == (["stop"] if choice.startswith("stop") else [])
        assert window.closing is (choice in {"leave", "stop"})
        assert window.isVisible() is (choice in {"busy", "stop_fail"})
    finally:
        window.active_task = None
        window.exit_console()


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows kernel events and mutexes")
def test_duplicate_process_restores_window_and_lock_recovers_after_exit(tmp_path):
    from console_windows import ConsoleInstance

    app = QApplication.instance() or QApplication([])
    instance = ConsoleInstance(source=True)
    home = tmp_path / uuid4().hex
    home.mkdir()
    instance.claim(home)
    window = ServerConsole(smoke=True)
    activation = QTimer(window)
    activation.timeout.connect(lambda: instance.activation_requested() and window.show_console())
    activation.start(10)
    environment = dict(os.environ, PYTHONPATH=str(Path(launcher.__file__).parent))
    child = """from pathlib import Path
import sys
from console_windows import ConsoleInstance, ConsoleAlreadyOpen
instance = ConsoleInstance(source=True)
try:
    instance.claim(Path(sys.argv[1]))
except ConsoleAlreadyOpen as exc:
    print('activated' if not str(exc) else str(exc), flush=True)
else:
    print('claimed', flush=True)
    sys.stdin.read()
"""
    alias = str(home / ".." / home.name)
    command = [sys.executable, "-c", child, alias]
    try:
        window.showMinimized()
        for hide in (False, True):
            if hide:
                window.hide()
            result = subprocess.run(command, env=environment, input=b"", capture_output=True, timeout=20, check=True)
            assert result.stdout.strip() == b"activated", result.stderr
            QTest.qWait(80)
            assert window.isVisible() and not window.isMinimized()
    finally:
        window.exit_console()
        instance.release(instance.handles)
    with subprocess.Popen(command, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            assert process.stdout.readline().strip() == b"claimed"
        finally:
            process.terminate()
            process.wait(timeout=10)
    try:
        assert instance.claim(home)
    finally:
        instance.release(instance.handles)


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows launcher path")
@pytest.mark.parametrize("accepted", [True, False])
def test_frozen_launcher_requests_uac_once_before_creating_window(tmp_path, monkeypatch, accepted):
    calls = []
    notices = []
    monkeypatch.setattr(launcher.sys, "frozen", True, raising=False)
    monkeypatch.setattr(launcher.sys, "argv", ["console.exe", "--home", str(tmp_path)])
    monkeypatch.setattr(launcher.ctypes.windll.shell32, "IsUserAnAdmin", lambda: False)
    monkeypatch.setattr(launcher.ctypes.windll.user32, "MessageBoxW", lambda *args: notices.append(args))
    monkeypatch.setattr(launcher, "request_elevation", lambda path: calls.append(path) or accepted)
    monkeypatch.setattr(launcher, "QApplication", lambda *_: pytest.fail("non-elevated maintenance window opened"))
    assert launcher.main() == (0 if accepted else 1)
    assert calls == [tmp_path.resolve()]
    assert len(notices) == int(not accepted)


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
        window.exit_console()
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
        window.exit_console()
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
        window.show_status({**snapshot, "service": {"state": "running", "owned": True},
                            "upgrade": {"phase": "rolled_back", "service_pending": True, "handoff_protocol": 2}})
        assert not window.operation_buttons["stop"].isEnabled()
        assert not window.operation_buttons["restart"].isEnabled()
        assert not window.operation_buttons["backup"].isEnabled()
        assert window.upgrade_page.resume.isEnabled()
        assert window.recheck_button.isEnabled()
        assert window.diagnostic_preflight.isEnabled()
        assert next(button for button in window.findChildren(QPushButton) if button.text() == "读取日志").isEnabled()
        refreshed = []
        monkeypatch.setattr(window, "refresh", lambda: refreshed.append(True))
        window.recheck_deployment()
        assert refreshed == [True]
        window.failed("status", "访问被拒绝")
        assert window.current is None and not open_web.isEnabled()
        assert not window.operation_buttons["stop"].isEnabled()
        assert window.web_card.value.text() == "无法检查"
    finally:
        window.timer.stop()
        release.set()
        window.pool.shutdown(wait=True)
        window.active_task = None
        window.exit_console()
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
            retry = next((button for button in dialog.buttons() if button.text() == "接续处理"), None)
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
        window.exit_console()
        app.processEvents()
