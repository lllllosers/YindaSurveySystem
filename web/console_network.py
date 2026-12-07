"""Network editor shared by the Windows console and first-install wizard."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from deployment.network import network_snapshot, network_values, verification_key


MODES = {"local": "仅本机访问", "lan": "局域网访问"}
LABELS = {"local": "本机", "office": "本办公室", "cross": "跨办公室", "public": "公网"}


def card(parent, title):
    frame = QFrame()
    frame.setObjectName("panel")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(18, 14, 18, 14)
    label = QLabel(title)
    label.setObjectName("section")
    layout.addWidget(label)
    parent.addWidget(frame)
    return layout


def note(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


def active_mode(config):
    if not config:
        return "尚未安装"
    mode = config.network_mode or ("local" if config.listen_host == "127.0.0.1" else "lan")
    return MODES[mode] + (" · 旧配置" if not config.network_mode else "")


def mapping(values):
    return (f"外部端口 {values['external_port']} → 内部端口 {values['web_port']}\n"
            f"服务器内部 IP {values['office_ip']} · 协议 TCP")


class NetworkEditor(QWidget):
    def __init__(self, current=None, adapters=()):
        super().__init__()
        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.mode = QComboBox()
        for key, title in MODES.items():
            self.mode.addItem(title, key)
        self.form.addRow("编辑模式", self.mode)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.form.addRow("Web 端口", self.port)
        self.lan = QWidget()
        fields = QFormLayout(self.lan)
        fields.setContentsMargins(0, 0, 0, 0)
        self.adapter = QComboBox()
        self.adapter.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.adapter.setMinimumContentsLength(22)
        fields.addRow("活动 IPv4 网卡", self.adapter)
        self.adapter_detail = note()
        fields.addRow(self.adapter_detail)
        self.firewall = QCheckBox("自动配置 Windows 防火墙")
        fields.addRow(self.firewall)
        fields.addRow(note("仅为本安装的网卡 IP 和 Web TCP 端口放行内网访问。"))
        self.wan = QLineEdit()
        self.wan.setPlaceholderText("路由器管理页显示的私有 WAN IPv4")
        self.outside = QLineEdit()
        self.outside.setPlaceholderText("留空时与内部端口相同")
        fields.addRow("路由器 WAN 地址（选填）", self.wan)
        fields.addRow("路由器外部端口（选填）", self.outside)
        self.form.addRow(self.lan)
        self.detail = note()
        self.form.addRow(self.detail)
        for widget in (self.mode, self.adapter):
            widget.currentIndexChanged.connect(self.refresh)
        self.firewall.toggled.connect(self.refresh)
        for widget in (self.wan, self.outside):
            widget.textChanged.connect(self.refresh)
        self.port.valueChanged.connect(self.refresh)
        self.load(current, adapters)

    def load(self, config, adapters):
        self.update_adapters(adapters, (config.network_adapter, config.office_ip) if config else None)
        if config and not config.network_mode and self.adapter.currentIndex() == 0:
            eligible = [i for i in range(1, self.adapter.count()) if self.adapter.itemData(i).address in config.allowed_hosts.split(",")]
            if len(eligible) == 1:
                self.adapter.setCurrentIndex(eligible[0])
        mode = config.network_mode or ("local" if config.listen_host == "127.0.0.1" else "lan") if config else "lan"
        self.mode.setCurrentIndex(self.mode.findData(mode))
        self.port.setValue(config.web_port if config else 8000)
        self.wan.setText(config.router_wan if config else "")
        self.outside.setText(str(config.external_port) if config and config.external_port else "")
        self.firewall.setChecked(bool(config and config.network_firewall))
        self.refresh()

    def update_adapters(self, adapters, selection=None):
        previous = self.adapter.currentData()
        if selection is None and previous:
            selection = previous.guid, previous.address
        self.adapter.clear()
        self.adapter.addItem("请选择活动网卡", None)
        for item in adapters:
            self.adapter.addItem(f"{item.alias} · {item.address} · {item.kind}", item)
            if selection == (item.guid, item.address):
                self.adapter.setCurrentIndex(self.adapter.count() - 1)
        if not any(selection or ()) and len(adapters) == 1:
            self.adapter.setCurrentIndex(1)
        elif selection and self.adapter.currentIndex() == 0:
            same_nic = [index for index, item in enumerate(adapters, 1) if item.guid == selection[0]]
            if len(same_nic) == 1:
                self.adapter.setCurrentIndex(same_nic[0])

    def values(self):
        mode = self.mode.currentData()
        if mode != "lan":
            return network_values(mode, self.port.value())
        outside = self.outside.text().strip()
        if outside and (not outside.isascii() or not outside.isdecimal() or len(outside) > 5 or int(outside) == 0):
            raise ValueError("路由器外部端口须为 1 至 65535。")
        return network_values(mode, self.port.value(), self.adapter.currentData(), wan=self.wan.text().strip(),
                              external_port=int(outside) if outside else 0, firewall=self.firewall.isChecked())

    def refresh(self):
        mode = self.mode.currentData()
        self.lan.setVisible(mode == "lan")
        adapter = self.adapter.currentData()
        self.adapter_detail.setText(f"本机地址 {adapter.address}" if adapter else "请选择连接办公室网络的网卡。")
        message = "网页仅可在本机打开。" if mode == "local" else ""
        if mode == "lan" and self.wan.text().strip():
            try:
                values = self.values()
                if values["router_wan"]:
                    message = mapping(values)
            except ValueError:
                pass  # Apply/finish reports the validation error after editing.
        self.detail.setText(message)
        self.detail.setVisible(bool(message))


class NetworkPage(QWidget):
    def __init__(self):
        super().__init__()
        self.snapshot = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 0)
        summary = card(layout, "当前生效配置")
        self.current = note("正在等待网络检查…")
        summary.addWidget(self.current)
        self.scan = QPushButton("检查当前网络")
        summary.addWidget(self.scan)
        addresses = card(layout, "访问地址与可达性")
        self.address_rows = {}
        for key, label in LABELS.items():
            row = QHBoxLayout()
            value = note(label + " · 未配置")
            row.addWidget(value, 1)
            copy = QPushButton("复制")
            copy.clicked.connect(lambda checked=False, key=key: self.copy(key))
            row.addWidget(copy)
            record = QPushButton("记录外机已确认") if key in {"office", "cross"} else None
            if record:
                row.addWidget(record)
            self.address_rows[key] = (value, copy, record)
            addresses.addLayout(row)
        editor = card(layout, "编辑网络配置")
        self.editor = NetworkEditor()
        editor.addWidget(self.editor)
        self.apply = QPushButton("查看变更并应用")
        self.apply.setObjectName("primary")
        editor.addWidget(self.apply)
        router = card(layout, "路由器端口转发")
        self.router = note("需要跨办公室访问时，由网络管理员设置路由器端口转发。")
        router.addWidget(self.router)
        self.copy_router = QPushButton("复制待应用转发参数")
        self.copy_router.clicked.connect(self.copy_mapping)
        router.addWidget(self.copy_router)
        security = card(layout, "Windows 防火墙")
        self.firewall = note("等待检查。")
        security.addWidget(self.firewall)
        self.repair = QPushButton("检查并修复本安装规则")
        security.addWidget(self.repair)
        self.recover = QPushButton("恢复上次网络设置")
        security.addWidget(self.recover)
        layout.addStretch()
        self.enable_actions(False)

    def render(self, result, *, reset=False):
        config = result.get("config")
        previous = self.snapshot.get("config")
        self.snapshot = result
        phases = {"applying": "变更未完成", "restoring": "原配置或规则尚未确认恢复",
                  "verifying_apply": "新配置的启动验证尚未完成", "verifying_restore": "原配置的复服验证尚未完成"}
        recovery = ("\n待恢复 · " + phases.get(result.get("recovery_phase"), "存在未完成的恢复记录")) if result.get("recovery") else ""
        self.current.setText(active_mode(config) + (f" · Web {config.web_port}\n当前端口监听 {', '.join(result['sockets']) if result.get('sockets') else '无或未核实'}"
                             if config else "") + recovery + ("\n网卡地址变化，请重新选择并应用。" if result.get("stale") else "")
                             + ("\n本机网页可用，局域网未监听。" if result.get("lan_ready") is False else "")
                             + "".join(f"\n{text}" for text in ([result["adapter_error"]] if result.get("adapter_error") else [])
                                       + result.get("binding_errors", [])))
        for key, (value, _, _) in self.address_rows.items():
            address = result.get("addresses", {}).get(key)
            record = result.get("verification", {}).get(key)
            status = ("本机接口已响应" if result.get("local_ok") else "本机响应未确认") if key == "local" else (
                "人工验证 " + record["time"] if record else "等待其他电脑现场验证" if key in {"office", "cross"} else "本期不开放公网")
            value.setText(f"{LABELS[key]} · {address or '未配置'}\n{status}")
        if reset or not previous or not config or network_snapshot(previous) != network_snapshot(config):
            self.editor.load(config, result.get("adapters", []))
        else:
            self.editor.update_adapters(result.get("adapters", []))
        scope = ""
        if config and config.office_subnet:
            scope = (f"\nWeb TCP {config.web_port} · 所选接口 {config.office_ip} · Windows {config.network_profile or '规则未授权'}"
                     "\n允许私有 IPv4 内网来源")
        self.firewall.setText(result.get("firewall", "未安装。") + scope)
        self.router.setText((mapping(network_snapshot(config)) + "\n" if config and config.router_wan else "") +
                            "在路由器的虚拟服务器或端口转发页面手动填写。为服务器设置 DHCP 地址保留或固定地址。")

    def enable_actions(self, available, *, read_only=False):
        config = self.snapshot.get("config")
        state = self.snapshot.get("service", {})
        owned = available and config and state.get("owned") and state.get("state") in {"running", "stopped"}
        stable = bool(owned and not self.snapshot.get("recovery") and not self.snapshot.get("install_pending"))
        self.scan.setEnabled(available or read_only)
        self.apply.setEnabled(stable)
        self.repair.setEnabled(bool(stable and (config.network_firewall or self.snapshot.get("rule_present"))))
        self.recover.setVisible(bool(self.snapshot.get("recovery")))
        self.recover.setEnabled(bool(available and config and state.get("owned")
                                     and state.get("state") in {"running", "stopped", "starting", "stopping"}))
        for key, (_, copy, record) in self.address_rows.items():
            address = self.snapshot.get("addresses", {}).get(key, "")
            copy.setEnabled(bool(address))
            if record:
                record.setEnabled(bool(stable and address and "\n" not in address))

    def verify_args(self, key):
        return (key, self.snapshot["addresses"][key], verification_key(self.snapshot["config"], self.snapshot["adapters"]))

    def copy(self, key):
        QApplication.clipboard().setText(self.snapshot["addresses"][key])

    def copy_mapping(self):
        try:
            values = self.editor.values()
        except ValueError as exc:
            self.editor.detail.setText(str(exc))
            self.editor.detail.show()
            return
        if values["router_wan"]:
            QApplication.clipboard().setText(mapping(values))
