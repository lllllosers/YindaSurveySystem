"""Network editor shared by the Windows console and first-install wizard."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from deployment.network import network_snapshot, network_values, verification_key


MODES = {"local": "仅本机访问", "lan": "局域网访问", "public": "公网访问"}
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
    return MODES[mode] + (" · 跨办公室" if config.router_wan else "") + (" · 旧配置" if not config.network_mode else "")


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
        self.form.addRow("Web 内部端口", self.port)
        self.lan = QWidget()
        fields = QFormLayout(self.lan)
        fields.setContentsMargins(0, 0, 0, 0)
        self.adapter = QComboBox()
        self.adapter.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.adapter.setMinimumContentsLength(22)
        fields.addRow("活动 IPv4 网卡", self.adapter)
        self.adapter_detail = note()
        fields.addRow(self.adapter_detail)
        self.cross = QCheckBox("允许跨办公室访问")
        fields.addRow(self.cross)
        self.cross_fields = QWidget()
        cross_form = QFormLayout(self.cross_fields)
        cross_form.setContentsMargins(0, 0, 0, 0)
        self.wan = QLineEdit()
        self.wan.setPlaceholderText("路由器管理页显示的私有 WAN IPv4")
        self.outside = QLineEdit()
        self.outside.setPlaceholderText("留空时与内部端口相同")
        self.upstream = QLineEdit()
        self.upstream.setPlaceholderText("例如 192.168.140.0/24")
        cross_form.addRow("路由器 WAN IPv4", self.wan)
        cross_form.addRow("路由器外部端口", self.outside)
        cross_form.addRow("授权上级网段", self.upstream)
        self.advanced = QCheckBox("高级设置 · 核对 NAT 转发来源")
        cross_form.addRow(self.advanced)
        self.source_fields = QWidget()
        advanced = QFormLayout(self.source_fields)
        advanced.setContentsMargins(0, 0, 0, 0)
        self.source_mode = QComboBox()
        for title, value in (("未确认，只保留办公室来源范围", ""), ("已确认保留上级客户端 IP", "upstream"),
                             ("已确认转换为单一服务器侧 IP", "translated")):
            self.source_mode.addItem(title, value)
        self.source_ip = QLineEdit()
        advanced.addRow("服务器看到的来源", self.source_mode)
        advanced.addRow("已核实的转换 IPv4", self.source_ip)
        advanced.addRow(note("若路由器转换来源，须在路由器端限制授权上级网段。软件无法从转换后的 IP 识别原客户端。"))
        cross_form.addRow(self.source_fields)
        fields.addRow(self.cross_fields)
        self.firewall = QCheckBox("授权配置本安装的 Windows 防火墙规则")
        fields.addRow(self.firewall)
        fields.addRow(note("只作用于所选网卡、当前 Windows 网络配置文件及 Web TCP 端口。其他防火墙规则由管理员管理。"))
        self.form.addRow(self.lan)
        self.detail = note()
        self.form.addRow(self.detail)
        for widget in (self.mode, self.adapter, self.source_mode):
            widget.currentIndexChanged.connect(self.refresh)
        for widget in (self.cross, self.advanced, self.firewall):
            widget.toggled.connect(self.refresh)
        for widget in (self.wan, self.outside, self.upstream, self.source_ip):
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
        self.upstream.setText(config.upstream_subnet if config else "")
        self.outside.setText(str(config.external_port) if config and config.external_port else "")
        self.cross.setChecked(bool(config and config.router_wan))
        source = config.forward_source if config else ""
        self.source_mode.setCurrentIndex(0 if not source else 1 if source == config.upstream_subnet else 2)
        self.source_ip.setText(source.removesuffix("/32") if source else "")
        self.advanced.setChecked(bool(source))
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

    def values(self):
        mode = self.mode.currentData()
        if mode != "lan" or not self.cross.isChecked():
            return network_values(mode, self.port.value(), self.adapter.currentData(), firewall=self.firewall.isChecked())
        source = self.source_mode.currentData()
        if source == "translated":
            source = self.source_ip.text().strip()
            if not source:
                raise ValueError("请填写已核实的转换来源 IPv4，或将转发来源设为未确认。")
        wan, upstream = self.wan.text().strip(), self.upstream.text().strip()
        if not wan or not upstream:
            raise ValueError("跨办公室访问需填写路由器 WAN 地址和授权上级网段。")
        external_port = int(self.outside.text()) if self.outside.text().strip() else self.port.value()
        if not 1 <= external_port <= 65535:
            raise ValueError("外部端口须为 1 至 65535。")
        return network_values(mode, self.port.value(), self.adapter.currentData(), wan=wan,
                              external_port=external_port, upstream=upstream, source=source, firewall=self.firewall.isChecked())

    def refresh(self):
        mode = self.mode.currentData()
        self.port.setEnabled(mode != "public")
        self.lan.setVisible(mode == "lan")
        self.cross_fields.setVisible(self.cross.isChecked())
        self.source_fields.setVisible(self.advanced.isChecked())
        self.source_ip.setEnabled(self.source_mode.currentData() == "translated")
        adapter = self.adapter.currentData()
        self.adapter_detail.setText(f"子网 {adapter.subnet} · 掩码 {adapter.netmask} · 网关 {adapter.gateway or '无'} · "
                                    f"{'DHCP' if adapter.dhcp == 'Dhcp' else '固定' if adapter.dhcp == 'Manual' else adapter.dhcp} · "
                                    f"Windows {adapter.profile or '未识别'}" if adapter else "请选择本服务使用的一个接口。")
        message = "本机模式只监听 127.0.0.1。" if mode == "local" else ""
        if mode == "public":
            message = "公网访问需 HTTPS 及独立安全部署，本期不可启用。"
        elif mode == "lan" and self.cross.isChecked():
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
        self.router = note("启用跨办公室访问后，在自己的路由器上手动设置虚拟服务器。")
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
                             if config else "") + recovery + ("\n选定网卡的 IPv4 或网段已变化，请重新确认。" if result.get("stale") else ""))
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
                     f"\n办公室来源 {config.office_subnet}")
            if config.router_wan:
                scope += f" · 转发来源 {config.forward_source or '尚未确认'}"
        self.firewall.setText(result.get("firewall", "未安装。") + scope)
        self.router.setText((mapping(network_snapshot(config)) + "\n" if config and config.router_wan else "") +
                            "在路由器的虚拟服务器或端口转发页面手动填写。为服务器设置 DHCP 地址保留或固定地址。")

    def enable_actions(self, available):
        config = self.snapshot.get("config")
        state = self.snapshot.get("service", {})
        owned = available and config and state.get("owned") and state.get("state") in {"running", "stopped"}
        stable = bool(owned and not self.snapshot.get("recovery") and not self.snapshot.get("install_pending"))
        self.scan.setEnabled(available)
        self.apply.setEnabled(stable and self.editor.mode.currentData() != "public")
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
