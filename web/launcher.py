"""The only formal Yinda Server Console GUI entry point."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
from pathlib import Path
import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QObject, Qt, QTimer, QTranslator, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QListWidget, QMainWindow, QMenu, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QSystemTrayIcon, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))
from server_console_core import CONSOLE_VERSION, ServerManager, safe_error
from server_setup import SetupWizard, DeploymentProgress
from branding import PRODUCT_NAME, asset, display_version
from console_windows import ConsoleAlreadyOpen, ConsoleInstance, request_elevation
from console_network import LABELS, MODES, NetworkPage, active_mode, card as section_card, note
from console_dialogs import QMessageBox
from console_upgrade import UpgradePage
from console_upgrade_progress import UpgradeProgress, save_diagnostics
from deployment.network import access_addresses, network_snapshot
from deployment.backup_files import DAMAGED, INCOMPLETE, LEGACY
from deployment.service import ServiceManager, describe_probe, probe_installation_health
from deployment.startup_state import (INSTALL_PENDING, NETWORK_PENDING, UPGRADE_SERVICE_PENDING, install_phase, journal_path,
                                      read_state, upgrade_maintenance_notice)

TASK_LABELS = {
    "upgrade_preview": "检查升级包", "upgrade_handoff": "准备升级", "upgrade_first_status": "检查原安装",
    "upgrade_cleanup": "清理升级暂存",
    "start": "启动后台服务", "stop": "停止后台服务", "restart": "重启后台服务", "stop_exit": "停止后台并退出",
    "backup": "备份数据", "verify_backup": "检查备份", "restore_data": "恢复数据", "recover_data": "接续数据维护",
    "preflight": "检查运行环境", "deploy": "安装并检查服务", "install": "安装后台服务",
    "install_autostart": "设置开机自启", "retry_startup": "接续启动",
    "uninstall": "卸载后台服务", "retry_archive": "接续归档", "repair_data_permissions": "修复资料访问",
    "network_scan": "检查网络", "setup_network": "检查安装网络", "network_apply": "更新网络设置",
    "network_recover": "恢复网络设置", "network_record": "记录网络验证", "logs": "读取日志",
}

STYLE = """
QWidget { color:#243b59; font-family:'Microsoft YaHei UI'; font-size:14px; }
QMainWindow, QDialog, QWizard, QWizardPage, QWidget#workspace { background:#f1f5fb; }
QFrame#sidebar { background:#12335c; border:0; }
QFrame#sidebar QLabel { color:#e4efff; background:transparent; }
QLabel#brand { font-size:24px; font-weight:700; } QLabel#brandSub { color:#a5c3ed; font-size:14px; }
QListWidget { background:transparent; border:0; outline:0; color:#b5cceb; }
QListWidget::item { padding:15px 18px; margin:3px 0; border-radius:8px; }
QListWidget::item:selected { background:#244f82; color:white; font-weight:600; }
QLabel#title { font-size:26px; font-weight:700; color:#153b6d; }
QLabel#hint { color:#647b98; background:transparent; } QLabel#eyebrow { color:#6683a6; font-size:12px; }
QLabel#version { color:#245a9c; background:#e1ecfc; padding:8px 14px; border-radius:15px; }
QFrame#panel, QFrame#statusCard { background:white; border:1px solid #d8e3f2; border-radius:13px; }
QFrame#statusCard QLabel, QFrame#panel QLabel { background:transparent; }
QLabel#cardTitle { color:#647b98; font-size:13px; } QLabel#cardValue { color:#205a9f; font-size:23px; font-weight:700; }
QLabel#section { font-size:16px; font-weight:600; } QLabel#address { font-size:23px; font-weight:600; color:#205a9f; }
QLabel#banner { color:#315f98; background:#e6eefb; border:1px solid #d2e0f6; border-radius:8px; padding:13px; }
QPushButton { background:white; border:1px solid #cbd9ed; border-radius:7px; padding:10px 16px; color:#244f82; }
QPushButton:hover { background:#e9f0fc; border-color:#81a9e0; } QPushButton:disabled { background:#edf1f8; color:#9baabd; border-color:#e0e7f0; }
QPushButton#primary { background:#2369c5; border-color:#2369c5; color:white; }
QPushButton#primary:hover { background:#1b55a2; } QPushButton#danger { color:#ae594d; }
QPushButton#primary:disabled, QPushButton#danger:disabled { background:#edf1f8; color:#9baabd; border-color:#e0e7f0; }
QPlainTextEdit, QTextEdit, QTreeWidget { background:white; border:1px solid #d5e1f1; border-radius:8px; padding:12px; }
QPlainTextEdit { font-family:'Cascadia Mono','Microsoft YaHei UI'; font-size:13px; }
QHeaderView::section { background:#e9eff9; padding:9px; border:0; }
QLineEdit,QComboBox { background:white; border:1px solid #c8d8ee; border-radius:5px; padding:7px; color:#244f82; }
QGroupBox { border:1px solid #d1ddf0; border-radius:7px; margin-top:13px; padding-top:16px; }
QGroupBox::title { subcontrol-origin:margin; left:10px; } QStatusBar { background:#e4ecf8; color:#647fa2; }
QProgressBar { border:0; background:#dce7f7; border-radius:5px; height:9px; } QProgressBar::chunk { background:#2876d4; border-radius:5px; }
QScrollArea, QScrollArea > QWidget > QWidget { background:transparent; }
"""


def icon():
    return QIcon(str(asset("YindaWebCenter.ico")))


class Bridge(QObject):
    done = Signal(str, object)
    error = Signal(str, str)
    progress = Signal(str, str, str)


class StatusCard(QFrame):
    def __init__(self, title, detail):
        super().__init__()
        self.setObjectName("statusCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        caption = QLabel(title)
        caption.setObjectName("cardTitle")
        self.value = QLabel("正在检查")
        self.value.setObjectName("cardValue")
        self.detail = QLabel(detail)
        self.detail.setWordWrap(True)
        self.detail.setObjectName("hint")
        layout.addWidget(caption)
        layout.addWidget(self.value)
        layout.addWidget(self.detail)

    def set_state(self, value, detail, good=False):
        self.value.setText(value)
        self.value.setStyleSheet("color:#256a50;" if good else "color:#a27638;")
        self.detail.setText(detail)


class ServerConsole(QMainWindow):
    def __init__(self, manager=None, *, instance=None, smoke=False):
        super().__init__()
        self.manager = manager or ServerManager()
        self.instance = instance
        self.install_claims = []
        self.install_target = None
        self.current = None
        self.addresses = []
        self.last_status = {}
        self.status_pending = False
        self.status_checked = False
        self.active_task = None
        self.closing = False
        self.close_prompt_open = False
        self.data_archived = False
        self.archive_pending = False
        self.wizard_open = False
        self.deployment_dialog = None
        self.status_error = ""
        self.network_inventory = None
        self.pending_network_mode = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.bridge = Bridge()
        self.bridge.done.connect(self.finished)
        self.bridge.error.connect(self.failed)
        self.bridge.progress.connect(self.show_progress)
        self.maintenance_controls = []
        self.config_controls = []
        self.tray_operations = {}
        self.setWindowTitle(PRODUCT_NAME + " · Web Center")
        self.setWindowIcon(icon())
        self.resize(1280, 850)
        self.setMinimumSize(1060, 680)
        self._build()
        self._tray()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.update_controls()
        if not smoke:
            self.timer.start(15000)
            self.refresh()

    def button(self, text, action, kind="", *, maintenance=False, configured=False):
        button = QPushButton(text)
        button.setObjectName(kind)
        button.clicked.connect(action)
        if maintenance:
            self.maintenance_controls.append((button, configured))
        elif configured:
            self.config_controls.append(button)
        return button

    def update_controls(self):
        configured = self.current is not None
        available = self.active_task is None and not self.wizard_open and not self.data_archived
        data_pending = self.last_status.get("data_recovery")
        upgrade = self.last_status.get("upgrade") or {}
        upgrade_notice = upgrade_maintenance_notice(upgrade)
        upgrading = bool(upgrade_notice)
        maintenance_available = available and not data_pending and not self.archive_pending and not upgrading and not self.upgrade_page.first
        diagnostics_available = maintenance_available or (available and upgrade_notice == UPGRADE_SERVICE_PENDING)
        self.upgrade_page.update_controls()
        for control, needs_config in self.maintenance_controls:
            control.setEnabled(maintenance_available and (configured if needs_config else self.status_checked and not self.status_error))
        for control in self.config_controls:
            control.setEnabled(configured)
        for control in (self.operation_buttons["preflight"], self.diagnostic_preflight):
            control.setEnabled(configured and diagnostics_available)
        service = self.last_status.get("service", {})
        stable_network = not self.last_status.get("network_recovery")
        pending_install = self.last_status.get("service_install_pending")
        owned = configured and service.get("owned")
        running = owned and service["state"] == "running"
        stopped = owned and service["state"] == "stopped"
        for action, enabled in (("start", stopped and stable_network and not pending_install), ("stop", running),
                                ("restart", running and stable_network and not pending_install),
                                ("backup", (running or stopped) and stable_network and not pending_install)):
            self.operation_buttons[action].setEnabled(bool(maintenance_available and enabled))
            self.tray_operations[action].setEnabled(bool(maintenance_available and enabled))
        data_available = maintenance_available and stable_network and not pending_install and (running or stopped)
        self.backup_now_button.setEnabled(bool(data_available))
        selection = self.selected_backup()
        self.verify_backup_button.setEnabled(bool(maintenance_available and configured and stable_network
                                                  and selection.get("digest")))
        self.restore_backup_button.setEnabled(bool(data_available and selection.get("recoverable")
                                                   and selection.get("alembic") == self.last_status.get("database", {}).get("revision")))
        self.backup_detail_button.setEnabled(bool(selection))
        self.data_recover_button.setVisible(bool(data_pending))
        self.data_recover_button.setEnabled(bool(available and stable_network and configured and not self.archive_pending))
        self.data_rollback_button.setVisible(bool(data_pending and data_pending.get("phase") == "target_ready"))
        self.data_rollback_button.setEnabled(self.data_recover_button.isEnabled())
        self.tray_status.setText("后台服务 · " + self.service_label(service))
        self.tray.setToolTip(self.tray_status.text())
        self.tray_operations["stop_exit"].setEnabled(bool(maintenance_available and running))
        self.tray_exit.setEnabled(not self.active_task and not self.wizard_open)
        self.retry_archive_button.setVisible(self.archive_pending)
        self.retry_archive_button.setEnabled(available and self.archive_pending)
        self.setup_button.setVisible(not configured and not self.status_error and not self.data_archived and not self.archive_pending)
        self.settings_install.setVisible(not configured and not self.data_archived and not self.archive_pending)
        state = service.get("state")
        self.settings_autostart.setEnabled(bool(maintenance_available and stable_network and not pending_install and owned
                                               and state in {"running", "stopped"} and not service.get("delayed")))
        self.retry_button.setEnabled(bool(maintenance_available and stable_network and configured
                                          and (state == "absent" or stopped or (running and pending_install))))
        self.recheck_button.setEnabled(bool(running and diagnostics_available))
        self.repair_acl_button.setEnabled(bool(maintenance_available and stable_network and configured and (owned or state == "absent")))
        self.uninstall_button.setEnabled(bool(maintenance_available and stable_network and configured and (running or stopped or state == "absent")))
        self.network.enable_actions(maintenance_available and not self.status_error,
                                    read_only=diagnostics_available and configured)

    def _build(self):
        workspace = QWidget()
        workspace.setObjectName("workspace")
        self.setCentralWidget(workspace)
        outer = QHBoxLayout(workspace)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(214)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(20, 30, 20, 24)
        mark = QLabel()
        mark.setPixmap(QPixmap(str(asset("BrandMark.png"))).scaled(76, 76, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        side_layout.addWidget(mark)
        brand = QLabel("引大调查")
        brand.setObjectName("brand")
        side_layout.addWidget(brand)
        sub = QLabel("数据采集系统\nWEB CENTER")
        sub.setObjectName("brandSub")
        side_layout.addWidget(sub)
        side_layout.addSpacing(32)
        self.nav = QListWidget()
        self.nav.addItems(["中心总览", "运行与诊断", "网络访问", "数据与备份", "安装与设置", "升级与维护"])
        side_layout.addWidget(self.nav, 1)
        side_layout.addWidget(QLabel("办公室数据中心\nWindows 后台服务"))
        outer.addWidget(side)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.pages = []
        for title, subtitle in (("Web Center 总览", "引大调查数据采集系统 · 运行状态与数据保护"), ("运行与诊断", "检查环境、管理后台服务、查看运行日志"),
                ("网络访问", "区分本机检查和办公室其他电脑的访问"), ("数据与备份", "备份和恢复期间暂停本安装的 Web 写入"),
                ("安装与设置", "首次安装、运行配置与后台服务设置"), ("升级与维护", "核验完整 ZIP 后升级本机安装")):
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(30, 27, 30, 22)
            layout.setSpacing(17)
            header = QHBoxLayout()
            headings = QVBoxLayout()
            caption = QLabel(title)
            caption.setObjectName("title")
            hint = QLabel(subtitle)
            hint.setObjectName("hint")
            headings.addWidget(caption)
            headings.addWidget(hint)
            header.addLayout(headings)
            header.addStretch()
            version = QLabel(f"控制台 · {display_version(CONSOLE_VERSION)}")
            version.setObjectName("version")
            header.addWidget(version)
            layout.addLayout(header)
            self.stack.addWidget(page)
            self.pages.append(layout)
        overview = self.pages[0]
        self.banner = QLabel("正在检查服务状态…")
        self.banner.setWordWrap(True)
        self.banner.setObjectName("banner")
        overview.addWidget(self.banner)
        self.setup_button = self.button("首次安装 / 运行配置", self.setup, "primary", maintenance=True)
        overview.addWidget(self.setup_button)
        cards = QHBoxLayout()
        self.web_card = StatusCard("WEB 后台服务", "无需保持控制台打开")
        self.database_card = StatusCard("POSTGRESQL 17", "独立于 Web 检查数据库连接")
        self.backup_card = StatusCard("最近完整备份", "数据库 + 调查成果文件")
        for card in (self.web_card, self.database_card, self.backup_card):
            cards.addWidget(card, 1)
        overview.addLayout(cards)
        access = QFrame()
        access.setObjectName("panel")
        access_layout = QVBoxLayout(access)
        access_layout.setContentsMargins(20, 16, 20, 16)
        label = QLabel("网络访问")
        label.setObjectName("cardTitle")
        access_layout.addWidget(label)
        self.url_label = QLabel("完成安装后显示访问地址")
        self.url_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.url_label.setObjectName("address")
        access_layout.addWidget(self.url_label)
        self.url_hint = QLabel("局域网地址为候选地址，需由办公室另一台电脑验证。")
        self.url_hint.setObjectName("hint")
        access_layout.addWidget(self.url_hint)
        modes = QHBoxLayout()
        for key, title in MODES.items():
            modes.addWidget(self.button(title, lambda checked=False, mode=key: self.open_network(mode)))
        access_layout.addLayout(modes)
        self.copy_button = self.button("复制访问地址", self.copy_url, configured=True)
        access_layout.addWidget(self.copy_button)
        overview.addWidget(access)
        actions = QGridLayout()
        self.operation_buttons = {}
        for index, (label, action, kind) in enumerate((("启动服务", "start", "primary"), ("停止服务", "stop", "danger"), ("重启服务", "restart", ""),
                ("打开工作页面", "open", ""), ("检查运行环境", "preflight", ""), ("立即备份", "backup", ""))):
            button = self.button(label, lambda checked=False, name=action: self.action(name), kind,
                                 maintenance=action not in {"open", "preflight"}, configured=action != "preflight")
            self.operation_buttons[action] = button
            actions.addWidget(button, index // 3, index % 3)
        overview.addLayout(actions)
        overview.addStretch()
        self.overview_detail = QLabel("安装完成后，可在这里查看数据库版本、磁盘空间和环境检查结果。")
        self.overview_detail.setObjectName("hint")
        self.overview_detail.setWordWrap(True)
        overview.addWidget(self.overview_detail)
        diagnostic_layout = self.pages[1]
        toolbar = QHBoxLayout()
        self.diagnostic_preflight = self.button("检查运行环境", lambda: self.action("preflight"))
        toolbar.addWidget(self.diagnostic_preflight)
        for label, name in (("安装后台服务", "install"), ("设置开机自启", "autostart")):
            toolbar.addWidget(self.button(label, lambda checked=False, a=name: self.action(a),
                                          maintenance=True, configured=True))
        diagnostic_layout.addLayout(toolbar)
        self.current_checks = QLabel("正在检查本次运行状态…")
        self.current_checks.setWordWrap(True)
        self.current_checks.setTextInteractionFlags(Qt.TextSelectableByMouse)
        diagnostic_layout.addWidget(self.current_checks)
        self.checks = QTreeWidget()
        self.checks.setHeaderLabels(["检查项目", "结果", "说明"])
        self.checks.setColumnWidth(0, 135)
        self.checks.setColumnWidth(1, 70)
        self.checks.setMinimumHeight(150)
        diagnostic_layout.addWidget(self.checks, 1)
        log_toolbar = QHBoxLayout()
        log_label = QLabel("运行日志")
        log_label.setObjectName("section")
        log_toolbar.addWidget(log_label)
        self.log_choice = QComboBox()
        for label, value in (("服务输出", "server"), ("控制台操作", "operations"), ("安装步骤", "install"),
                             ("健康探测", "startup-probes"), ("环境检查", "preflight"), ("备份", "backup")):
            self.log_choice.addItem(label, value)
        log_toolbar.addWidget(self.log_choice)
        log_toolbar.addWidget(self.button("读取日志", self.read_logs, configured=True))
        log_toolbar.addWidget(self.button("打开日志目录",
                                          lambda: self.current and self.open_folder(self.current.data_root / "logs"),
                                          configured=True))
        log_toolbar.addWidget(self.button("导出脱敏诊断",
                                          lambda: save_diagnostics(self, self.manager.home), configured=True))
        diagnostic_layout.addLayout(log_toolbar)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("每份日志只显示最近 100 行。")
        diagnostic_layout.addWidget(self.log_view, 1)
        self.network = NetworkPage()
        self.pages[2].addWidget(self.scroll_panel(self.network))
        self.network.scan.clicked.connect(self.scan_network)
        self.network.apply.clicked.connect(self.apply_network)
        self.network.editor.mode.currentIndexChanged.connect(self.update_controls)
        self.network.repair.clicked.connect(lambda: self.apply_network(repair=True))
        self.network.recover.clicked.connect(self.recover_network)
        for key, (_, _, record) in self.network.address_rows.items():
            if record:
                record.clicked.connect(lambda checked=False, key=key: self.record_network(key))
        self.build_data_page()
        self.upgrade_page = UpgradePage(self)
        self.pages[5].addWidget(self.scroll_panel(self.upgrade_page))
        settings_panel = QWidget()
        settings_layout = QVBoxLayout(settings_panel)
        settings_layout.setContentsMargins(0, 0, 8, 0)
        self.pages[4].addWidget(self.scroll_panel(settings_panel))
        identity = section_card(settings_layout, "安装信息")
        self.settings = note()
        identity.addWidget(self.settings)
        folders = QHBoxLayout()
        folders.addWidget(self.button("打开程序目录", lambda: self.open_folder(self.manager.home)))
        folders.addWidget(self.button("打开数据目录", lambda: self.open_folder(self.current.data_root), configured=True))
        identity.addLayout(folders)
        runtime = section_card(settings_layout, "运行设置")
        self.autostart_state = note("开机自启 · 未确认")
        runtime.addWidget(self.autostart_state)
        self.settings_autostart = self.button("设置为自动延迟启动", lambda: self.action("autostart"), maintenance=True, configured=True)
        runtime.addWidget(self.settings_autostart)
        runtime.addWidget(self.button("修改网络运行配置", self.open_network, configured=True))
        self.settings_install = self.button("首次安装", self.setup, "primary", maintenance=True)
        runtime.addWidget(self.settings_install)
        repair = section_card(settings_layout, "维护与修复")
        self.retry_button = self.button("接续已初始化的安装并启动", lambda: self.action("retry_startup"),
                                        maintenance=True, configured=True)
        repair.addWidget(self.retry_button)
        self.recheck_button = self.button("重新检查网页就绪", self.recheck_deployment, maintenance=True, configured=True)
        repair.addWidget(self.recheck_button)
        self.repair_acl_button = self.button("修复当前用户的数据访问权限", lambda: self.action("repair_data_permissions"),
                                             maintenance=True, configured=True)
        repair.addWidget(self.repair_acl_button)
        repair.addWidget(self.button("检查运行环境", lambda: self.action("preflight"), maintenance=True, configured=True))
        uninstall = section_card(settings_layout, "卸载管理")
        uninstall.addWidget(note("卸载会停止后台服务。数据库、成果和备份保留，程序目录内的数据按原流程归档。"))
        self.uninstall_button = self.button("卸载后台服务并保留数据", lambda: self.action("uninstall"), "danger",
                                            maintenance=True, configured=True)
        uninstall.addWidget(self.uninstall_button)
        self.retry_archive_button = self.button("接续卸载与归档", lambda: self.action("retry_archive"),
                                                maintenance=True, configured=True)
        uninstall.addWidget(self.retry_archive_button)
        settings_layout.addStretch()
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.currentRowChanged.connect(lambda row: self.scan_network() if row == 2 else None)
        self.nav.setCurrentRow(0)

    @staticmethod
    def scroll_panel(panel):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(panel)
        return scroll

    def _tray(self):
        self.tray = QSystemTrayIcon(icon(), self)
        menu = QMenu(self)
        self.tray_status = menu.addAction("后台服务 · 未确认")
        self.tray_status.setEnabled(False)
        menu.addSeparator()
        menu.addAction("打开控制台", self.show_console)
        self.config_controls.append(menu.addAction("打开工作页面", self.open_web))
        self.config_controls.append(menu.addAction("复制访问地址", self.copy_url))
        menu.addSeparator()
        for label, operation in (("启动服务", "start"), ("停止服务", "stop"),
                                 ("重启服务", "restart"), ("立即备份", "backup")):
            self.tray_operations[operation] = menu.addAction(label, lambda checked=False, op=operation: self.action(op))
        menu.addSeparator()
        self.tray_exit = menu.addAction("退出控制台", self.exit_console)
        self.tray_operations["stop_exit"] = menu.addAction("停止服务并退出", self.stop_and_exit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.show_console() if reason == QSystemTrayIcon.DoubleClick else None)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def show_console(self):
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        active = QApplication.activeModalWidget() or self
        active.raise_()
        active.activateWindow()

    def submit(self, name, function):
        if self.active_task or self.wizard_open or self.closing or self.data_archived:
            return False
        if name == "status":
            if self.status_pending:
                return False
            self.status_pending = True
        else:
            self.active_task = name
            self.update_controls()
            label = TASK_LABELS.get(name, "维护本系统")
            self.statusBar().showMessage(f"操作已接受，状态检查结束后开始{label}…" if self.status_pending else f"正在{label}…")

        def worker():
            try:
                self.bridge.done.emit(name, function())
            except Exception as exc:
                self.bridge.error.emit(name, safe_error(exc))
        self.pool.submit(worker)
        return True

    def refresh(self):
        self.submit("status", self.manager.status)

    def finished(self, name, result):
        if self.closing:
            return
        if name in TASK_LABELS:
            self.statusBar().showMessage(f"{TASK_LABELS[name]}已完成")
        if name in {"upgrade_preview", "upgrade_handoff", "upgrade_first_status"}:
            self.active_task = None
            if name == "upgrade_handoff":
                self.statusBar().showMessage(result)
                self.exit_console()
                return
            if name == "upgrade_preview":
                self.upgrade_page.reviewed(result)
            else:
                self.upgrade_page.reset_selection()
                self.upgrade_page.render(result)
                config = result.get("config")
                if (self.upgrade_page.first and config and config.install_root == self.manager.home
                        and upgrade_maintenance_notice(result.get("upgrade")) == UPGRADE_SERVICE_PENDING):
                    self.current = config
                    self.last_status["upgrade"] = result["upgrade"]
                    for index in (1, 2):
                        item = self.nav.item(index)
                        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEnabled)
                    QTimer.singleShot(0, self.refresh)
            self.update_controls()
            return
        if name == "upgrade_cleanup":
            self.active_task = None
            self.update_controls()
            return
        if name in {"network_scan", "setup_network"}:
            self.network_inventory = result["adapters"]
            self.network.render(result)
            if self.pending_network_mode:
                self.network.editor.mode.setCurrentIndex(self.network.editor.mode.findData(self.pending_network_mode))
                self.pending_network_mode = None
            self.active_task = None
            self.update_controls()
            if name == "setup_network":
                QTimer.singleShot(0, self.setup)
            else:
                self.statusBar().showMessage("网络检查完成")
            return
        if name == "status":
            self.status_pending = False
            if not self.active_task and not self.wizard_open:
                self.show_status(result)
            return
        retry_archive = False
        if name == "deploy":
            self.finish_install_claim()
            if self.deployment_dialog:
                self.deployment_dialog.finish(result if isinstance(result, dict) else {"message": str(result)})
            self.timer.start(15000)
        elif name == "preflight":
            self.show_checks(result)
            self.nav.setCurrentRow(1)
            self.statusBar().showMessage("环境检查通过。" if result["ok"] else "环境检查发现问题，请查看详细说明。")
        elif name == "stop_exit":
            self.active_task = None
            self.exit_console()
            return
        elif name == "logs":
            self.log_view.setPlainText(str(result))
            self.statusBar().showMessage("日志已读取")
        elif name in {"uninstall", "retry_archive"}:
            retry_archive = self.show_archive_result(result)
        elif name in {"backup", "verify_backup", "restore_data", "recover_data"}:
            self.data_progress.setText(str(result))
            self.log_view.setPlainText(str(result))
            self.statusBar().showMessage("数据维护已完成")
        else:
            self.log_view.setPlainText(str(result))
            self.statusBar().showMessage(str(result).splitlines()[-1])
            if name == "repair_data_permissions":
                QMessageBox.information(self, "操作结果", str(result))
        self.active_task = None
        self.update_controls()
        if retry_archive:
            self.action("retry_archive")
        elif name.startswith("network_"):
            QMessageBox.information(self, "网络操作完成", str(result))
            QTimer.singleShot(0, self.scan_network)
            QTimer.singleShot(0, self.refresh)
        elif name not in {"preflight", "logs"} and not self.data_archived:
            QTimer.singleShot(0, self.refresh)

    def build_data_page(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 8, 0)
        overview = section_card(layout, "数据概况")
        self.backup_details = note("正在检查数据存储。")
        self.backup_details.setTextFormat(Qt.TextFormat.PlainText)
        self.backup_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.backup_details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        overview.addWidget(self.backup_details)
        actions = section_card(layout, "常用操作")
        buttons = QHBoxLayout()
        self.backup_now_button = self.button("立即备份", lambda: self.action("backup"), "primary")
        self.verify_backup_button = self.button("核验备份", self.verify_backup)
        self.restore_backup_button = self.button("恢复数据", self.confirm_data_restore, "danger")
        self.backup_detail_button = self.button("查看备份详情", self.show_backup_detail)
        for button in (self.backup_now_button, self.verify_backup_button, self.restore_backup_button,
                       self.backup_detail_button, self.button("打开备份目录", self.open_backups, configured=True)):
            buttons.addWidget(button)
        buttons.addStretch()
        actions.addLayout(buttons)
        backups = section_card(layout, "备份历史")
        self.backup_history = QTreeWidget()
        self.backup_history.setRootIsDecorated(False)
        self.backup_history.setUniformRowHeights(True)
        self.backup_history.setHeaderLabels(["备份时间", "大小", "完整性", "软件版本", "数据兼容性"])
        self.backup_history.setColumnWidth(0, 176)
        self.backup_history.setColumnWidth(1, 85)
        self.backup_history.setColumnWidth(2, 145)
        self.backup_history.setColumnWidth(3, 240)
        self.backup_history.setMinimumHeight(190)
        self.backup_history.currentItemChanged.connect(self.update_controls)
        self.backup_history.itemDoubleClicked.connect(self.show_backup_detail)
        backups.addWidget(self.backup_history)
        operation = section_card(layout, "操作进度")
        self.data_progress = note("暂无正在执行的数据维护。")
        self.data_progress.setTextFormat(Qt.TextFormat.PlainText)
        self.data_progress.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        operation.addWidget(self.data_progress)
        resume = QHBoxLayout()
        self.data_recover_button = self.button("接续处理", self.confirm_data_recovery, "primary")
        self.data_rollback_button = self.button("恢复维护前的数据", lambda: self.confirm_data_recovery(rollback=True), "danger")
        resume.addWidget(self.data_recover_button)
        resume.addWidget(self.data_rollback_button)
        resume.addStretch()
        operation.addLayout(resume)
        layout.addStretch()
        scroll = self.scroll_panel(panel)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.pages[3].addWidget(scroll)

    @staticmethod
    def backup_size(value):
        if value is None:
            return "—"
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1024 or unit == "TB":
                return f"{value:.1f} {unit}" if unit != "B" else f"{value} B"
            value /= 1024

    def selected_backup(self):
        item = self.backup_history.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else {}

    def render_backups(self, status):
        name = self.selected_backup().get("name")
        self.backup_history.blockSignals(True)
        try:
            self.backup_history.clear()
            active = None
            for backup in status.get("backups", ()):
                stamp = backup.get("created_at") or backup["name"]
                stamp = stamp[:19].replace("T", " ")
                build = display_version((backup.get("build") or {}).get("version") or "—")
                same_structure = backup.get("alembic") == status.get("database", {}).get("revision")
                item = QTreeWidgetItem([stamp, self.backup_size(backup.get("size")), backup["integrity"],
                                       build, ("可用于本安装" if same_structure and backup.get("recoverable") else "查看详情")])
                item.setData(0, Qt.ItemDataRole.UserRole, backup)
                self.backup_history.addTopLevelItem(item)
                if backup["name"] == name:
                    active = item
            if active or self.backup_history.topLevelItemCount():
                self.backup_history.setCurrentItem(active or self.backup_history.topLevelItem(0))
        finally:
            self.backup_history.blockSignals(False)
        config = status.get("config")
        if not config:
            self.backup_details.setText("尚无可用的安装数据。")
            return
        phase = (status.get("data_recovery") or {}).get("phase")
        state = {"preparing": "待确认原服务状态", "changing": "待恢复原数据库与业务文件",
                 "target_ready": "已核验恢复数据，待接续后台", "rollback_ready": "原数据已核验，待接续后台",
                 "backup_ready": "待接续原服务状态"}.get(phase, "无待处理维护")
        backup = status.get("backup") or {}
        created = backup.get("created_at") or "暂无"
        self.backup_details.setText(f"最近完整备份　{created[:19].replace('T', ' ')}\n"
                                    f"数据存储位置　{config.data_root}\n"
                                    f"数据盘剩余　{status.get('disk', '—')}\n维护状态　{state}")
        if phase:
            self.data_progress.setText(state + "。请使用下方接续入口。")

    def show_backup_detail(self):
        row = self.selected_backup()
        if not row:
            return
        build = row.get("build") or {}
        detail = f"存储位置　{row['path']}\n数据库　{row.get('database') or '未知'}\n数据库结构　{row.get('alembic') or '未知'}\n"
        detail += f"软件版本　{build.get('version', '未知')}\n业务文件　{row.get('file_count', '未知')}\n{row['integrity']}"
        if row["integrity"] == LEGACY:
            detail += "\n旧格式缺少原始校验清单。请保留原件并由维护人员在隔离环境核对。"
        elif row["integrity"] in {DAMAGED, INCOMPLETE}:
            detail += "\n请保留现有目录，核对备份过程和文件后再选择恢复点。"
        elif not row["recoverable"] or row["alembic"] != self.last_status.get("database", {}).get("revision"):
            detail += "\n当前安装身份、数据库或结构版本未与此备份匹配。"
        dialog = QMessageBox(QMessageBox.Icon.Information, "备份详情", detail, QMessageBox.StandardButton.Close, self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.exec()

    def data_task(self, name, handler, *args, **kwargs):
        if self.submit(name, lambda: handler(*args, **kwargs,
                       progress=lambda detail: self.bridge.progress.emit("data", "running", detail))):
            self.data_progress.setText("正在准备维护操作。")
            self.nav.setCurrentRow(3)

    def verify_backup(self):
        row = self.selected_backup()
        if row.get("digest"):
            self.data_task("verify_backup", self.manager.verify_backup, row["name"])

    def confirm_data_restore(self):
        row = self.selected_backup()
        if not row.get("recoverable"):
            return
        message = f"恢复点　{row['created_at']}\n{row['path']}\n\n"
        message += ("备份时间之后的 Web 管理员、业务用户、任务、成果和影像会被替换。"
                    "恢复前会生成完整安全备份。恢复完成后所有用户需要重新登录。")
        if (QMessageBox.question(self, "确认所选恢复点", message, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
                and QMessageBox.warning(self, "最后确认", "现在停止后台写入并恢复所选数据？",
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes):
            self.data_task("restore_data", self.manager.restore_data, row["name"], row["digest"])

    def confirm_data_recovery(self, checked=False, *, rollback=False):
        message = ("确认用恢复前安全备份替换已恢复的数据？" if rollback else
                   "确认接续未完成的维护？若数据库或业务目录切换中断，将恢复安全备份中的原数据。")
        if QMessageBox.question(self, "接续数据维护", message, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.data_task("recover_data", self.manager.recover_data, rollback=rollback)

    def show_archive_result(self, result):
        self.archive_pending = result.archive_pending
        self.data_archived = result.archived or result.retained
        self.banner.setText(result.message)
        self.web_card.set_state("待确认" if result.archive_pending else "已移除", "Windows 后台服务")
        self.statusBar().showMessage("归档待处理" if result.archive_pending else "卸载完成")
        self.log_view.setPlainText(result.message + ("\n\n" + result.diagnostics if result.diagnostics else ""))
        if self.data_archived:
            self.current = None
            self.last_status = {}
            self.url_label.setText("后台服务已移除")
            self.settings.setText(result.message)
            self.timer.stop()
        dialog = QMessageBox(QMessageBox.Icon.Warning if result.archive_pending else QMessageBox.Icon.Information,
                             "数据归档", result.message, QMessageBox.StandardButton.Close, self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        if result.diagnostics:
            dialog.setDetailedText(result.diagnostics)
        retry = dialog.addButton("接续处理", QMessageBox.ButtonRole.ActionRole) if result.archive_pending else None
        dialog.exec()
        return retry is not None and dialog.clickedButton() is retry

    def show_checks(self, result):
        self.checks.clear()
        for row in result.get("checks", []):
            item = QTreeWidgetItem([row["name"], {"pass": "通过", "error": "需处理", "notice": "提示"}[row["level"]], row["detail"]])
            item.setForeground(1, QColor("#a65247" if row["level"] == "error" else "#256a50"))
            self.checks.addTopLevelItem(item)

    @staticmethod
    def service_label(state):
        names = {"absent": "未安装", "running": "运行中", "stopped": "已停止", "starting": "启动中", "stopping": "停止中"}
        status = state.get("state")
        label = names.get(status, "未确认")
        if status in names and status != "absent" and not state.get("owned"):
            label += "（归属不符）"
        return label

    def show_status(self, result):
        self.status_checked = True
        self.status_error = ""
        self.last_status = result
        if not self.upgrade_page.first:
            self.upgrade_page.render(result)
        self.current = result["config"]
        self.addresses = result["addresses"]
        archive = result.get("archive")
        self.archive_pending = bool(archive and archive.archive_pending)
        self.data_archived = bool(archive and (archive.archived or archive.retained))
        self.render_backups(result)
        self.statusBar().showMessage("最近检查 " + result["checked_at"])
        if not self.current:
            self.current_checks.setText("尚无本安装的运行配置。")
            self.banner.setText("尚未完成首次安装。请到“安装与设置”开始，控制台会引导创建本系统专用数据库。")
            self.web_card.set_state("尚未安装", "正式 Windows 后台服务")
            self.database_card.set_state("等待配置", "使用本机 PostgreSQL 17")
            self.backup_card.set_state("暂无备份", "完成安装后可立即备份")
            self.url_label.setText("完成安装后显示访问地址")
            self.url_hint.setText("尚未配置网络")
            self.autostart_state.setText("开机自启 · 未确认")
            self.settings.setText(f"版本：{display_version(CONSOLE_VERSION)}\n程序目录：{self.manager.home}\n\n请使用完整交付包。旧版数据接续请联系维护人员。")
        else:
            config = self.current
            state = result["service"]
            connected = result["database"].get("connected", False)
            self.banner.setText(result["readiness"])
            service_label = self.service_label(state)
            probes = [describe_probe(probe) for probe in result.get("probes", [])]
            web, db = probes or ("未执行", "未执行")
            owner = "属于本安装" if state["owned"] else "未确认属于本安装"
            connection = "已连接" if connected else "未确认连接"
            self.current_checks.setText(f"Windows 服务 {service_label} · {owner}\nWeb 探测 {web}\n"
                                        f"数据库 {connection} · 健康探测 {db}\n综合就绪 {result['readiness']}")
            self.web_card.set_state("运行正常" if result["web"] else service_label,
                                    result["readiness"] + "\n开机自启：" + ("已配置" if state.get("automatic") else "未确认"),
                                    result["web"])
            database = result["database"]
            revision = database.get("revision")
            self.database_card.set_state("连接正常" if connected else "未连接",
                                         "数据版本匹配" if revision and revision == database.get("head") else "请检查数据连接和版本",
                                         connected)
            backup = result["backup"]
            self.backup_card.set_state("已有完整备份" if backup else "暂无完整备份",
                                       backup.get("created_at") or "可在“数据与备份”创建完整备份", bool(backup))
            addresses = ({"local": config.local_url} if result.get("lan_ready") is False else
                         access_addresses(config, self.addresses))
            self.url_label.setText("\n".join(f"{LABELS[key]} · {address.splitlines()[0]}" for key, address in addresses.items()))
            self.url_hint.setText("当前模式 · " + active_mode(config) +
                                  (" · 外机可达性见网络检查" if "office" in addresses else ""))
            self.overview_detail.setText(f"版本 {display_version(CONSOLE_VERSION)}   /   数据盘剩余 {result['disk']}\n环境检查：" + ("通过" if result["preflight"].get("ok") else "尚未执行或需处理"))
            self.settings.setText(f"{display_version(CONSOLE_VERSION)}\n程序：{config.install_root}\n数据：{config.data_root}\n"
                                  f"后台服务：{service_label}")
            autostart = "未确认或未启用"
            if state.get("automatic") and state.get("owned"):
                autostart = "自动延迟启动" if state.get("delayed") else "自动启动"
            self.autostart_state.setText("开机自启 · " + autostart)
            self.show_checks(result["preflight"])
        if archive:
            self.banner.setText(archive.message)
            self.settings.setText(archive.message)
            if not self.current:
                self.web_card.set_state("后台已移除", archive.message.splitlines()[0])
        self.update_controls()

    def failed(self, name, message):
        if self.closing:
            return
        if name == "status":
            self.status_pending = False
            if not self.active_task and not self.wizard_open:
                self.status_checked = True
                self.statusBar().showMessage("状态检查未完成")
                self.banner.setText("状态检查未完成：" + message)
                self.status_error = message
                self.current_checks.setText("本次检查无法完成：" + message)
                self.current = None
                self.last_status = {}
                for card in (self.web_card, self.database_card, self.backup_card):
                    card.set_state("无法检查", message)
                self.url_label.setText("访问地址未确认")
                self.url_hint.clear()
                self.network.render({})
                self.backup_details.setText(message)
                self.settings.setText(message)
                self.overview_detail.clear()
                self.update_controls()
            return
        if name in {"network_scan", "setup_network"}:
            self.active_task = None
            self.network.render({})
            self.network.current.setText("无法检查当前网络。" + message)
            self.update_controls()
            if name == "setup_network":
                self.network_inventory = []
                QMessageBox.warning(self, "无法读取网卡", "仍可选择仅本机安装。" + message)
                QTimer.singleShot(0, self.setup)
            return
        self.statusBar().showMessage(message)
        if name == "upgrade_preview":
            self.upgrade_page.result.setText("未能核验升级包。请确认文件来自负责人后重新选择。")
        self.log_view.setPlainText(message)
        if name in {"backup", "verify_backup", "restore_data", "recover_data"}:
            self.data_progress.setText(message)
        if name == "deploy":
            self.finish_install_claim()
            if self.deployment_dialog:
                try:
                    config = self.manager.config
                except (OSError, ValueError, KeyError):
                    config = None
                if config:
                    message += f"\n保留的安装配置：{config.config_file}\n已完成的步骤见上方。安装后的服务可接续或卸载，数据库与文件按原位置保留。"
                self.deployment_dialog.finish(error=message, can_uninstall=config is not None)
            self.timer.start(15000)
        else:
            if name == "stop_exit":
                self.show_console()
            QMessageBox.warning(self, "操作未完成", message)
        self.active_task = None
        self.update_controls()
        if name == "upgrade_handoff" and self.upgrade_page.first and self.upgrade_page.home:
            home = self.upgrade_page.home
            self.submit("upgrade_first_status", lambda: self.upgrade_page.load_installation(home))
        if name.startswith("network_"):
            QTimer.singleShot(0, self.scan_network)
        QTimer.singleShot(0, self.refresh)

    def copy_url(self, checked=False, *, local=False, lan=False):
        if self.current:
            if local:
                value = self.current.local_url
            elif lan:
                value = "\n".join(self.last_status.get("urls", []))
            elif self.last_status.get("lan_ready") is False:
                value = self.current.local_url
            else:
                addresses = access_addresses(self.current, self.addresses)
                value = next((addresses[key].splitlines()[0] for key in ("cross", "office", "local") if key in addresses), "")
            if value:
                QApplication.clipboard().setText(value)

    def open_web(self, checked=False, *, local=False):
        if self.current:
            local = local or self.last_status.get("lan_ready") is False
            QDesktopServices.openUrl(QUrl(self.current.local_url if local else self.current.public_base_url or self.current.local_url))

    def open_backups(self):
        if self.current:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.current.data_root / "backups")))

    @staticmethod
    def open_folder(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def open_network(self, mode=None):
        if mode:
            self.pending_network_mode = mode
            self.network.editor.mode.setCurrentIndex(self.network.editor.mode.findData(mode))
        if self.nav.currentRow() != 2:
            self.nav.setCurrentRow(2)
        elif mode:
            self.scan_network()

    def scan_network(self):
        self.submit("network_scan", self.manager.network_status)

    def apply_network(self, checked=False, *, repair=False):
        config = self.network.snapshot.get("config")
        if not config:
            return
        expected = network_snapshot(config)
        try:
            values = expected if repair else self.network.editor.values()
        except ValueError as exc:
            QMessageBox.warning(self, "请检查网络配置", str(exc))
            return
        mode = "局域网访问" if values["office_ip"] else "仅本机访问"
        message = f"新设置：{mode}，地址 {values['office_ip'] or '127.0.0.1'}，Web 端口 {values['web_port']}。\n"
        if values["router_wan"]:
            message += f"路由器访问地址 http://{values['router_wan']}:{values['external_port']}\n"
        if values["network_firewall"]:
            message += "将自动配置本安装的 Windows 防火墙规则，允许内网访问 Web 端口。\n"
        elif config.network_firewall or (repair and self.network.snapshot.get("rule_present")):
            message += "将移除本安装的专属防火墙规则。\n"
        message += "运行中的服务会短暂停止并重新验证就绪，其他网页用户将暂时断开。"
        if QMessageBox.question(self, "确认网络变更", message, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) == QMessageBox.Yes:
            self.submit("network_apply", lambda: self.manager.apply_network(values, expected, repair=repair))

    def recover_network(self):
        if QMessageBox.question(self, "恢复网络设置", "恢复上次变更前的网络配置、专属防火墙规则及服务状态？",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.submit("network_recover", self.manager.recover_network)

    def record_network(self, key):
        args = self.network.verify_args(key)
        if QMessageBox.question(self, "记录其他电脑验证", f"确认已在{LABELS[key]}的另一台电脑访问 {args[1]} 并打开工作页面？",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.submit("network_record", lambda: self.manager.record_network(*args))

    def action(self, name):
        if name == "open":
            return self.open_web()
        if (not self.current and name != "retry_archive") or self.active_task or self.wizard_open:
            return
        if name == "backup" and QMessageBox.question(self, "备份数据库与成果", "备份期间将短暂停止本系统 Web，完成后恢复原有状态。现在开始备份？") != QMessageBox.Yes:
            return
        if name == "backup":
            self.data_task(name, self.manager.backup)
            return
        if name == "uninstall" and QMessageBox.question(
                self, "卸载 Web Center", "确认停止并卸载本安装的后台服务？数据库、成果和备份会保留。"
                "若数据在程序目录内，会整体归档到同级目录。卸载后退出控制台即可手动移除程序目录。") != QMessageBox.Yes:
            return
        if name == "repair_data_permissions" and QMessageBox.question(
                self, "修复数据访问权限", "为当前运行控制台的 Windows 用户授予数据目录、成果、日志和备份的读取权限？") != QMessageBox.Yes:
            return
        handler = "install_autostart" if name == "autostart" else name
        self.submit(name, getattr(self.manager, handler))

    def setup(self):
        if self.active_task or not self.status_checked or self.wizard_open:
            return
        if self.status_error:
            QMessageBox.warning(self, "无法读取安装配置", self.status_error)
            return
        if self.network_inventory is None and isinstance(self.manager, ServerManager):
            self.submit("setup_network", self.manager.network_status)
            return
        self.wizard_open = True
        self.update_controls()
        self.timer.stop()
        wizard = SetupWizard(self.manager.home, self.current, self.network_inventory or (), self)
        accepted = wizard.exec() == QDialog.DialogCode.Accepted
        self.wizard_open = False
        if accepted:
            args = (wizard.config, wizard.deploy_mode, wizard.username, wizard.password, wizard.database_admin)
            wizard.clear_secrets()
            if self.instance:
                try:
                    self.install_target = wizard.config.install_root.resolve()
                    self.install_claims = self.instance.claim(self.install_target)
                except (ConsoleAlreadyOpen, OSError) as exc:
                    self.install_target = None
                    self.timer.start(15000)
                    self.update_controls()
                    QMessageBox.warning(self, "安装目录不可用", str(exc) or "该目录已有控制台打开。")
                    return
            self.open_deployment_progress()
            submitted = self.submit("deploy", lambda: self.manager.deploy(*args, progress=self.bridge.progress.emit))
            if not submitted:
                self.finish_install_claim()
                self.deployment_dialog.finish(error="当前另一个维护操作正在执行，请等待其完成后重试；安装未被提交。")
        else:
            wizard.clear_secrets()
            self.timer.start(15000)
            self.update_controls()
            self.refresh()

    def finish_install_claim(self):
        if not self.instance or self.install_target is None:
            return
        try:
            if self.manager.home.resolve() != self.install_target:
                self.instance.release(self.install_claims)
            else:
                self.instance.claim(self.manager.home)  # Add the persisted installation UUID after first save.
        except (OSError, ConsoleAlreadyOpen) as exc:
            QMessageBox.warning(self, "无法确认控制台实例身份", str(exc) or "此安装已在其他控制台打开。")
            QTimer.singleShot(0, self.exit_console)
        finally:
            self.install_target = None
            self.install_claims = []

    def open_deployment_progress(self):
        self.deployment_dialog = DeploymentProgress(self)
        self.deployment_dialog.retry_button.clicked.connect(lambda: self.deployment_followup("retry"))
        self.deployment_dialog.uninstall_button.clicked.connect(lambda: self.deployment_followup("uninstall"))
        self.deployment_dialog.recheck_button.clicked.connect(self.recheck_deployment)
        self.deployment_dialog.show()

    def recheck_deployment(self):
        if self.active_task or self.wizard_open:
            return
        if upgrade_maintenance_notice(self.last_status.get("upgrade")) == UPGRADE_SERVICE_PENDING:
            self.refresh()
            return
        if not self.deployment_dialog or not self.deployment_dialog.isVisible():
            self.open_deployment_progress()
        self.deployment_dialog.begin_recheck()
        self.submit("deploy", lambda: self.manager.recheck(progress=self.bridge.progress.emit))

    def deployment_followup(self, action):
        self.deployment_dialog.accept()
        try:
            self.current = self.manager.config
        except Exception as exc:
            QMessageBox.warning(self, "无法读取安装配置", safe_error(exc))
            return
        if action == "retry":
            self.setup()
        else:
            self.action("uninstall")

    def show_progress(self, step, state, detail):
        if step == "data":
            self.data_progress.setText(detail)
            self.statusBar().showMessage(detail)
            return
        if self.deployment_dialog:
            if state == "notice":
                self.deployment_dialog.detail.append(detail)
            else:
                self.deployment_dialog.update_step(step, state, detail)

    def read_logs(self):
        if self.current:
            name = self.log_choice.currentData()
            self.submit("logs", lambda: self.manager.logs(name))

    def exit_console(self):
        if self.active_task or self.wizard_open:
            self.statusBar().showMessage("请等待当前操作完成后再退出控制台。")
            return
        self.closing = True
        self.close()

    def stop_and_exit(self):
        if not self.tray_operations["stop_exit"].isEnabled():
            return
        if QMessageBox.question(self, "确认停止后台服务",
                "停止服务会中断其他用户的网页访问。确认停止本安装的服务并退出控制台？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.submit("stop_exit", self.manager.stop)

    def closeEvent(self, event):
        if self.closing:
            self.timer.stop()
            self.tray.hide()
            self.pool.shutdown(wait=False)
            event.accept()
            return
        event.ignore()
        if self.active_task or self.wizard_open or self.close_prompt_open:
            self.statusBar().showMessage("请等待当前操作完成后再关闭控制台。")
            return
        choices = QMessageBox(QMessageBox.Question, "关闭 Web Center 控制台", "请选择关闭方式。", parent=self)
        tray = choices.addButton("收起到系统托盘，后台继续运行", QMessageBox.ActionRole)
        tray.setEnabled(self.tray.isVisible())
        leave = choices.addButton("退出控制台，后台继续运行", QMessageBox.ActionRole)
        stop = choices.addButton("停止服务并退出控制台", QMessageBox.DestructiveRole)
        stop.setEnabled(self.tray_operations["stop_exit"].isEnabled())
        cancel = choices.addButton(QMessageBox.Cancel)
        cancel.setText("取消")
        choices.setDefaultButton(tray if tray.isEnabled() else leave)
        choices.setEscapeButton(cancel)
        self.close_prompt_open = True
        try:
            choices.exec()
        finally:
            self.close_prompt_open = False
        if choices.clickedButton() == tray and tray.isEnabled():
            self.hide()
        elif choices.clickedButton() == leave:
            QTimer.singleShot(0, self.exit_console)
        elif choices.clickedButton() == stop:
            self.stop_and_exit()


def diagnose_health(manager, output):
    # This entry point only reads settings, SCM/ownership and the two local HTTP endpoints.
    try:
        config = manager.require_config()
        readiness = ServiceManager(config).check_readiness()
        pending = read_state(config, journal_path(config)) is not None
        incomplete = install_phase(config) in {"preparing", "verifying"}
        if pending or incomplete:
            readiness.update(ready=False, reason=NETWORK_PENDING if pending else INSTALL_PENDING)
        state = readiness["service"]
        result = {"source": "frozen" if getattr(sys, "frozen", False) else "source", "version": CONSOLE_VERSION,
                  "service": {key: state.get(key) for key in ("state", "owned", "pid")},
                  "ready": readiness["ready"], "reason": readiness["reason"],
                  "probes": readiness["probes"] or probe_installation_health(config)}
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        result = {"error": type(exc).__name__, "phase": "configuration"}
    with output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    return 1 if "error" in result else 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path)
    parser.add_argument("--smoke-worker-exe", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--smoke-test", action="store_true")
    modes.add_argument("--probe-health", type=Path, metavar="NEW_JSON")
    modes.add_argument("--first-upgrade", action="store_true")
    modes.add_argument("--upgrade-progress", type=Path)
    args = parser.parse_args()
    if args.smoke_worker_exe:
        if not args.smoke_test:
            parser.error("--smoke-worker-exe requires --smoke-test")
        from deployment.upgrade_handoff import spawn_worker
        from deployment.windows_network import network_adapters
        try:
            network_adapters()
        except (OSError, RuntimeError, ValueError):
            return 1
        if sys.platform == "win32":
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            if not kernel.SetStdHandle(-11, None) or not kernel.SetStdHandle(-12, None):
                return 1
        child = spawn_worker([str(args.smoke_worker_exe), "--upgrade-smoke-test"], args.smoke_worker_exe.parent)
        child.communicate(b"{}", timeout=45)
        if child.returncode != 0:
            return 1
    manager = ServerManager(args.home)
    if args.probe_health:
        return diagnose_health(manager, args.probe_health)
    frozen = getattr(sys, "frozen", False)
    admin = False
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("YindaSurvey.WebCenter")
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        if args.upgrade_progress and frozen and not admin:
            return 1
        if frozen and not args.smoke_test and not admin:
            if (request_elevation(manager.home, first_upgrade=True) if args.first_upgrade else request_elevation(manager.home)):
                return 0
            ctypes.windll.user32.MessageBoxW(None, "未取得管理员权限，控制台未打开。请重新双击程序并允许 UAC 请求。",
                                             "Web Center", 0x30)
            return 1
    app = QApplication(sys.argv)
    QLocale.setDefault(QLocale("zh_CN"))
    translator = QTranslator(app)
    if translator.load("qtbase_zh_CN", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    app.setApplicationName(PRODUCT_NAME + " Web Center")
    app.setWindowIcon(icon())
    app.setStyleSheet(STYLE)
    if args.upgrade_progress:
        try:
            progress = UpgradeProgress(manager.home, args.upgrade_progress)
            progress.show()
            progress.confirm_visible()
        except (OSError, ValueError, RuntimeError, KeyError):
            QMessageBox.warning(None, "升级窗口未打开", "请返回控制台查看升级状态和诊断。")
            return 1
        return app.exec()
    instance = ConsoleInstance(source=not admin) if sys.platform == "win32" and not args.smoke_test else None
    try:
        if instance:
            instance.claim(manager.home)
        window = ServerConsole(manager, instance=instance, smoke=args.smoke_test)
        if args.first_upgrade:
            window.timer.stop()
            window.upgrade_page.set_first_upgrade()
            for index in range(5):
                item = window.nav.item(index)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            window.nav.setCurrentRow(5)
            window.update_controls()
            if args.home and (manager.home / "config/deployment.json").is_file():
                window.submit("upgrade_first_status", lambda: window.upgrade_page.load_installation(manager.home))
        elif frozen and admin and not args.smoke_test:
            from deployment.upgrade_handoff import cleanup_finished
            if (manager.home / "config/deployment.json").is_file():
                QTimer.singleShot(0, lambda: window.submit("upgrade_cleanup", lambda: cleanup_finished(manager.home)))
        window.show()
        if instance:
            activation = QTimer(window)
            activation.timeout.connect(lambda: instance.activation_requested() and window.show_console())
            activation.start(150)
        if args.smoke_test:
            QTimer.singleShot(1200, window.exit_console)
        return app.exec()
    except ConsoleAlreadyOpen as exc:
        if str(exc):
            QMessageBox.information(None, "控制台已运行", str(exc))
        return 0
    except OSError as exc:
        QMessageBox.warning(None, "无法取得控制台运行权限", safe_error(exc))
        return 1
    finally:
        if instance:
            instance.release(instance.handles)


if __name__ == "__main__":
    raise SystemExit(main())
