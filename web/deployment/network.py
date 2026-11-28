"""Shared network model for the console, wizard and Windows runtime."""
from dataclasses import asdict, dataclass
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
import json
from uuid import UUID


PRIVATE = tuple(IPv4Network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
NETWORK_FIELDS = ("network_mode", "web_port", "listen_host", "allowed_hosts", "network_adapter", "office_ip",
                  "office_subnet", "router_wan", "external_port", "upstream_subnet", "forward_source", "network_firewall",
                  "network_profile")


def private_network(value):
    if "/" not in value:
        raise ValueError("网段须以 CIDR 表示，例如 192.168.140.0/24。")
    network = IPv4Network(value)
    if not any(network.subnet_of(parent) for parent in PRIVATE):
        raise ValueError("请输入受信的私有 IPv4 网段。")
    return network


def private_host(value, network):
    address = IPv4Address(value)
    if address not in network or (network.prefixlen < 31 and address in (network.network_address, network.broadcast_address)):
        raise ValueError("IPv4 地址必须是对应授权网段内的主机地址。")
    return address


@dataclass(frozen=True)
class Adapter:
    guid: str
    alias: str
    address: str
    prefix: int
    gateway: str
    dhcp: str
    profile: str
    kind: str

    @property
    def subnet(self):
        return str(IPv4Interface(f"{self.address}/{self.prefix}").network)

    @property
    def netmask(self):
        return str(IPv4Interface(f"{self.address}/{self.prefix}").netmask)


def network_values(mode, port, adapter=None, *, wan="", external_port=0, upstream="", source="", firewall=False):
    if mode not in {"local", "lan"}:
        raise ValueError("公网访问需另行配置 HTTPS，本期无法启用。")
    if not 1 <= port <= 65535 or port == 5432:
        raise ValueError("Web 端口须为 1 至 65535，且不能使用 PostgreSQL 默认端口 5432。")
    values = dict(network_mode=mode, web_port=port, listen_host="127.0.0.1", allowed_hosts="127.0.0.1,localhost",
                  network_adapter="", office_ip="", office_subnet="", router_wan="", external_port=0,
                  upstream_subnet="", forward_source="", network_firewall="", network_profile="")
    if mode == "local":
        return values
    if not adapter:
        raise ValueError("请选择一个当前活动的 IPv4 网卡。")
    subnet = private_network(adapter.subnet)
    private_host(adapter.address, subnet)
    if firewall and (adapter.profile not in {"Domain", "Private", "Public"} or not adapter.alias or any(c in adapter.alias for c in "*?[]")):
        raise ValueError("无法安全确认网卡或 Windows 网络配置文件，暂不能配置专属防火墙规则。")
    values.update(listen_host="0.0.0.0", network_adapter=str(UUID(adapter.guid)), office_ip=adapter.address,
                  office_subnet=str(subnet), allowed_hosts=values["allowed_hosts"] + "," + adapter.address,
                  network_firewall="enabled" if firewall else "", network_profile=adapter.profile if firewall else "")
    if wan or upstream or external_port or source:
        if not (wan and upstream):
            raise ValueError("跨办公室访问需填写路由器 WAN 地址和授权上级网段。")
        upper = private_network(upstream)
        if subnet.overlaps(upper):
            raise ValueError("上级网段须与服务器所在办公室网段分开。")
        private_host(wan, upper)
        outside = external_port or port
        if not 1 <= outside <= 65535:
            raise ValueError("外部端口须为 1 至 65535。")
        if source == "upstream":
            source = str(upper)
        elif source:
            if "/" not in source:
                source = str(private_host(source, subnet if IPv4Address(source) in subnet else upper)) + "/32"
            authorized = private_network(source)
            if authorized != upper and not (authorized.prefixlen == 32 and
                                            (authorized.subnet_of(subnet) or authorized.subnet_of(upper))):
                raise ValueError("转发来源须是授权上级网段，或服务器侧已核实的单一转换来源 IPv4。")
        values.update(router_wan=wan, external_port=outside, upstream_subnet=str(upper), forward_source=source,
                      allowed_hosts=values["allowed_hosts"] + "," + wan)
    return values


def validate_network(config):
    if not config.network_mode:
        if any(getattr(config, key) for key in NETWORK_FIELDS[4:]):
            raise ValueError("新增网络字段需要明确网络模式。")
        return  # Legacy deployments keep their exact bind and Host contract.
    if config.web_port == config.db_port:
        raise ValueError("Web 端口不能与 PostgreSQL 端口相同。")
    adapter = None
    if config.network_mode == "lan":
        subnet = private_network(config.office_subnet)
        adapter = Adapter(config.network_adapter, "active", config.office_ip, subnet.prefixlen, "", "", config.network_profile, "")
        if adapter.subnet != config.office_subnet:
            raise ValueError("网卡 IPv4 与办公室网段不一致。")
    expected = network_values(config.network_mode, config.web_port, adapter, wan=config.router_wan,
        external_port=config.external_port, upstream=config.upstream_subnet, source=config.forward_source,
        firewall=bool(config.network_firewall))
    if network_snapshot(config) != expected:
        raise ValueError("运行配置中的监听地址、Host 或网络字段不一致，请使用统一网络设置。")


def network_snapshot(config):
    return {key: getattr(config, key) for key in NETWORK_FIELDS}


def matching_adapter(config, adapters):
    return next((adapter for adapter in adapters if adapter.guid == config.network_adapter and
                 adapter.address == config.office_ip and adapter.subnet == config.office_subnet), None)


def validate_active(config, adapters):
    if config.network_mode == "lan" and not matching_adapter(config, adapters):
        raise ValueError("所选网卡的 IPv4 或网段已变化。请刷新网卡并重新确认网络设置。")


def access_addresses(config, addresses):
    if not config:
        return {}
    result = {"local": config.local_url}
    if config.network_mode == "lan":
        if config.office_ip in addresses:
            result["office"] = f"http://{config.office_ip}:{config.web_port}"
            if config.router_wan:
                result["cross"] = f"http://{config.router_wan}:{config.external_port}"
    elif not config.network_mode and config.listen_host != "127.0.0.1":
        hosts = set(config.allowed_hosts.split(","))
        candidates = [f"http://{ip}:{config.web_port}" for ip in addresses
                      if ip in hosts and config.listen_host in {"0.0.0.0", ip}]
        if candidates:
            result["office"] = "\n".join(candidates)
    if config.public_base_url:
        result["public"] = config.public_base_url
    return result


def verification_key(config, adapters):
    payload = [config.installation_id, network_snapshot(config),
               sorted((asdict(a) for a in adapters), key=lambda a: (a["guid"], a["address"]))]
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class OfficeSourceFilter:
    """Apply the configured source boundary independently of unmanaged Windows rules."""
    def __init__(self, app, config):
        self.app = app
        self.networks = [IPv4Network(v) for v in ("127.0.0.0/8", config.office_subnet, config.forward_source) if v]

    async def __call__(self, scope, receive, send):
        if scope["type"] in {"http", "websocket"}:
            try:
                client = IPv4Address((scope.get("client") or ("",))[0])
            except ValueError:
                client = None
            if client is None or not any(client in network for network in self.networks):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"Client network not permitted"})
                return
        await self.app(scope, receive, send)
